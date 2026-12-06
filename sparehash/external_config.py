# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 SpareHash contributors

"""Configuration for outbound Prometheus policy queries."""

import math
import re
from dataclasses import dataclass
from ipaddress import ip_address
from urllib.parse import urlsplit

MAX_POLICIES = 8
POLICY_FIELDS = (
    "name", "url", "query", "poll_interval_seconds", "request_timeout_seconds", "max_lease_seconds",
)


@dataclass(frozen=True, slots=True)
class ExternalPolicy:
    name: str
    url: str
    query: str
    poll_interval_seconds: float
    request_timeout_seconds: float
    max_lease_seconds: float

    @property
    def endpoint(self) -> str:
        base = self.url.rstrip("/")
        return base if urlsplit(base).path.endswith("/api/v1/query") else base + "/api/v1/query"


@dataclass(frozen=True, slots=True)
class ExternalConfig:
    enabled: bool = False
    policies: tuple[ExternalPolicy, ...] = ()


def _validate_endpoint(url: object) -> None:
    if (not isinstance(url, str) or not 1 <= len(url) <= 2048 or not url.isascii()
            or any(ord(char) <= 32 or ord(char) == 127 for char in url)
            or any(char in url for char in "\\?#%")):
        raise ValueError("external policy URL must be a plain HTTP(S) instant query endpoint")
    try:
        parsed = urlsplit(url)
        hostname = parsed.hostname or ""
        if ":" in hostname:
            ip_address(hostname)
            host_valid = True
        else:
            host_valid = len(hostname) <= 253 and all(
                re.fullmatch(r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?", label)
                for label in hostname.removesuffix(".").split(".")
            )
        if (parsed.scheme in {"http", "https"} and host_valid
                and re.fullmatch(r"(?:\[[a-fA-F0-9:.]+\]|[a-zA-Z0-9.-]+)(?::[0-9]+)?", parsed.netloc)
                and parsed.port != 0
                and re.fullmatch(r"(?:/[a-zA-Z0-9._~-]+)*/?", parsed.path)
                and not {".", ".."}.intersection(parsed.path.split("/"))):
            return
    except ValueError:
        pass
    raise ValueError("external policy URL must be a plain HTTP(S) instant query endpoint")


def _validate_policy(policy: ExternalPolicy) -> None:
    if not isinstance(policy.name, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,31}", policy.name):
        raise ValueError("external policy name must contain 1–32 ASCII letters, digits, underscores or hyphens")
    _validate_endpoint(policy.url)
    if (not isinstance(policy.query, str) or not policy.query.strip() or len(policy.query) > 4096
            or any(ord(c) < 32 and c not in "\t\n\r" for c in policy.query)):
        raise ValueError("external policy query must be nonempty and at most 4096 characters")
    interval, timeout, lease = (
        policy.poll_interval_seconds, policy.request_timeout_seconds, policy.max_lease_seconds,
    )
    if any(type(value) not in (int, float) or not 0.1 <= value <= 3600
           or not math.isfinite(value) for value in (interval, timeout, lease)):
        raise ValueError("external policy timings must be finite numbers from 0.1 to 3600 seconds")
    if not timeout < interval or not interval + timeout < lease:
        raise ValueError("external policy requires timeout < interval and interval + timeout < lease")


def validate_external(cfg: ExternalConfig) -> None:
    if type(cfg.enabled) is not bool:
        raise ValueError("external.enabled must be a boolean")
    if len(cfg.policies) > MAX_POLICIES or (cfg.enabled and not cfg.policies):
        raise ValueError(f"external supports at most {MAX_POLICIES} policies and requires one when enabled")
    names: set[str] = set()
    for policy in cfg.policies:
        _validate_policy(policy)
        if policy.name in names:
            raise ValueError("duplicate external policy name")
        names.add(policy.name)


def parse_external(raw: object) -> ExternalConfig:
    if not isinstance(raw, dict) or set(raw) - {"enabled", "policies"}:
        raise ValueError("external must be a table containing only enabled and policies")
    if raw and "enabled" not in raw:
        raise ValueError("external.enabled must be explicitly configured")
    enabled = raw.get("enabled", False)
    policies = raw.get("policies", [])
    if not isinstance(policies, list) or len(policies) > MAX_POLICIES:
        raise ValueError(f"external.policies must be an array of up to {MAX_POLICIES} tables")
    if any(not isinstance(policy, dict) or set(policy) != set(POLICY_FIELDS) for policy in policies):
        raise ValueError("each external policy must include exactly the documented fields")
    cfg = ExternalConfig(enabled, tuple(ExternalPolicy(**policy) for policy in policies))
    validate_external(cfg)
    return cfg
