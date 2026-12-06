# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 SpareHash contributors

"""Bounded instant queries and isolated workers for external safety policies."""

from __future__ import annotations

import json
import re
import ssl
import time
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from enum import StrEnum
from queue import Full, Queue
from threading import Event, Thread
from typing import TYPE_CHECKING, Protocol

from .external_config import ExternalPolicy

if TYPE_CHECKING:
    from urllib3 import PoolManager

MAX_BODY = 16_384
MAX_PAST_SKEW = 30
MAX_FUTURE_SKEW = 5
_NUMBER = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")


class Decision(StrEnum):
    CLEAR = "CLEAR"
    BLOCKED = "BLOCKED"
    UNKNOWN = "UNKNOWN"


@dataclass(frozen=True, slots=True)
class Result:
    decision: Decision
    reason: str


@dataclass(frozen=True, slots=True)
class Poll:
    policy: str
    sequence: int
    requested_at: float
    deadline: float


INVALID = Result(Decision.UNKNOWN, "invalid response")
UNAVAILABLE = Result(Decision.UNKNOWN, "transport unavailable (requires urllib3 2.8 or newer in 2.x)")


def _unique_pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result


def _reject_constant(_value: str) -> None:
    raise ValueError("nonfinite JSON number")


def parse_response(body: bytes, *, wall_time: float) -> Result:
    """Validate a single Prometheus scalar or single-series instant vector."""
    if not body or len(body) > MAX_BODY:
        return INVALID
    try:
        payload = json.loads(body.decode("utf-8"), parse_int=Decimal, parse_float=Decimal,
                             parse_constant=_reject_constant, object_pairs_hook=_unique_pairs)
        if (not isinstance(payload, dict) or payload.get("status") != "success"
                or set(payload) - {"status", "data", "warnings", "infos"}
                or any(payload.get(key, []) != [] for key in ("warnings", "infos"))):
            return INVALID
        data = payload.get("data")
        if not isinstance(data, dict) or set(data) != {"result", "resultType"}:
            return INVALID
        sample = data["result"]
        match data["resultType"]:
            case "scalar":
                pass
            case "vector":
                if not isinstance(sample, list) or len(sample) != 1 or not isinstance(sample[0], dict):
                    return INVALID
                entry = sample[0]
                metric = entry.get("metric")
                if (set(entry) != {"metric", "value"} or not isinstance(metric, dict)
                        or any(not isinstance(value, str) for value in metric.values())):
                    return INVALID
                sample = entry["value"]
            case _:
                return INVALID
        if not isinstance(sample, list) or len(sample) != 2:
            return INVALID
        timestamp, number = sample
        if not isinstance(timestamp, Decimal) or not timestamp.is_finite() or not 0 <= timestamp <= 253402300799:
            return INVALID
        now = Decimal(str(wall_time))
        if not now - MAX_PAST_SKEW <= timestamp <= now + MAX_FUTURE_SKEW:
            return Result(Decision.UNKNOWN, "evaluation timestamp outside allowed skew")
        if not isinstance(number, str) or len(number) > 128 or not _NUMBER.fullmatch(number):
            return INVALID
        value = Decimal(number)
        if value == 1:
            return Result(Decision.CLEAR, "policy permits mining")
        if value == 0:
            return Result(Decision.BLOCKED, "policy denied mining")
        return INVALID
    except (ValueError, InvalidOperation, RecursionError):
        return INVALID


class QueryProvider(Protocol):
    def query(self) -> Result: ...
    def close(self) -> None: ...


class Prometheus:
    def __init__(self, policy: ExternalPolicy, pool: PoolManager | None = None, *,
                 wall_clock: Callable[[], float] = time.time) -> None:
        import urllib3

        version = re.fullmatch(r"2\.([0-9]+)\.[0-9]+(?:\.post[0-9]+)?", urllib3.__version__)
        if version is None or int(version[1]) < 8:
            raise ImportError("external policies require urllib3 >=2.8.0,<3")
        self.policy = policy
        self.wall_clock = wall_clock
        self.http_error = urllib3.exceptions.HTTPError
        self.timeout = urllib3.Timeout(connect=policy.request_timeout_seconds, read=policy.request_timeout_seconds)
        self.pool = pool if pool is not None else urllib3.PoolManager(
            num_pools=1, maxsize=1, block=True, ssl_context=ssl.create_default_context(), retries=False,
        )

    def query(self) -> Result:
        response = None
        connection = None
        reusable = False
        try:
            response = self.pool.request(
                "GET", self.policy.endpoint, fields={"query": self.policy.query},
                headers={"Accept": "application/json", "Accept-Encoding": "identity"},
                redirect=False, retries=False, timeout=self.timeout, pool_timeout=self.policy.request_timeout_seconds,
                preload_content=False, decode_content=False,
            )
            # urllib3 can return a fully read connection to the pool at EOF.
            # Retain it until validation so rejected values cannot reuse it.
            connection = response.connection
            if response.status != 200:
                return Result(Decision.UNKNOWN, "unexpected HTTP status")
            encoding = response.headers.getlist("Content-Encoding")
            if encoding and (len(encoding) != 1 or encoding[0].strip().lower() != "identity"):
                return Result(Decision.UNKNOWN, "unsupported content encoding")
            body = response.read(MAX_BODY + 1, decode_content=False)
            if len(body) > MAX_BODY:
                return Result(Decision.UNKNOWN, "response too large")
            result = parse_response(body, wall_time=self.wall_clock())
            reusable = result.decision is not Decision.UNKNOWN
            return result
        except (self.http_error, OSError, ValueError):
            return Result(Decision.UNKNOWN, "HTTP request failed")
        finally:
            if response is not None:
                try:
                    if not reusable:
                        with suppress(OSError):
                            response.close()
                        if connection is not None:
                            with suppress(OSError):
                                connection.close()
                finally:
                    response.release_conn()

    def close(self) -> None:
        self.pool.clear()


class PollWorkers:
    """One daemon worker and one outstanding request per configured policy."""

    def __init__(self, policies: tuple[ExternalPolicy, ...],
                 enqueue: Callable[[Callable[[], None]], None]) -> None:
        self._closed = Event()
        self._enqueue = enqueue
        self._queues: dict[str, Queue[Poll | None]] = {}
        self._busy: set[str] = set()
        self.finish: Callable[[Poll, Result], None] = lambda _poll, _result: None
        for policy in policies:
            try:
                provider = Prometheus(policy)
            except (ImportError, OSError):
                continue
            requests: Queue[Poll | None] = Queue(maxsize=1)
            thread = Thread(target=self._serve, args=(provider, requests), name="external-policy", daemon=True)
            try:
                thread.start()
            except RuntimeError:
                provider.close()
                continue
            self._queues[policy.name] = requests

    def request(self, poll: Poll) -> bool:
        if self._closed.is_set() or poll.policy in self._busy:
            return False
        requests = self._queues.get(poll.policy)
        if requests is None:
            self.finish(poll, UNAVAILABLE)
            return True
        self._busy.add(poll.policy)
        requests.put_nowait(poll)
        return True

    def _serve(self, provider: QueryProvider, requests: Queue[Poll | None]) -> None:
        try:
            while not self._closed.is_set():
                poll = requests.get()
                if poll is None or self._closed.is_set():
                    break
                result = provider.query()
                if not self._closed.is_set():
                    self._deliver_later(poll, result)
        finally:
            provider.close()

    def _deliver_later(self, poll: Poll, result: Result) -> None:
        def deliver() -> None:
            self._busy.remove(poll.policy)
            if not self._closed.is_set():
                self.finish(poll, result)

        self._enqueue(deliver)

    def close(self) -> None:
        self._closed.set()
        for requests in self._queues.values():
            with suppress(Full):
                requests.put_nowait(None)
