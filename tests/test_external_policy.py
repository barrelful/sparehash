# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 SpareHash contributors

import json
import ssl
import sys
from dataclasses import asdict, replace
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, HTTPServer
from queue import Queue
from threading import Event, Thread
from unittest.mock import Mock
from urllib.parse import parse_qs, urlsplit

import pytest
from hypothesis import example, given
from hypothesis import strategies as st
from urllib3._collections import HTTPHeaderDict
from urllib3.exceptions import ReadTimeoutError, SSLError

from sparehash import config
from sparehash.external_config import MAX_POLICIES, ExternalPolicy
from sparehash.external_policy import MAX_BODY, Decision, Poll, PollWorkers, Prometheus
from sparehash.external_policy import parse_response as parse_prometheus_response

POLICY = ExternalPolicy("memory", "https://monitor.example/api/v1/query", "memory_ok == bool 1", 5, 1, 12)


def parse_response(body):
    return parse_prometheus_response(body, wall_time=123)


def payload(result: object, result_type: str = "scalar") -> bytes:
    return json.dumps({"status": "success", "data": {"resultType": result_type, "result": result}}).encode()


@pytest.mark.parametrize(("body", "decision"), [
    (payload([123, "1"]), Decision.CLEAR),
    (payload([{"metric": {"server": "test"}, "value": [123, "1e0"]}], "vector"), Decision.CLEAR),
    (payload([123, "0"]), Decision.BLOCKED),
    (payload([123, "1.00000000000000000000000000000000000001"]), Decision.UNKNOWN),
    (payload([123, "0.99999999999999999999999999999999999999"]), Decision.UNKNOWN),
    (payload([123, "NaN"]), Decision.UNKNOWN),
    (payload([123, "Inf"]), Decision.UNKNOWN),
    (payload([123, True]), Decision.UNKNOWN),
    (payload([123, 1]), Decision.UNKNOWN),
    (payload([True, "1"]), Decision.UNKNOWN),
    (payload([123, "1"], "matrix"), Decision.UNKNOWN),
    (payload([], "vector"), Decision.UNKNOWN),
    (payload([{"metric": {}, "value": [123, "1"]}] * 2, "vector"), Decision.UNKNOWN),
    (b'{"status":"error","status":"success","data":{"resultType":"scalar","result":[123,"1"]}}', Decision.UNKNOWN),
    (b'{"status":"success","warnings":["sensitive"],"data":{"resultType":"scalar","result":[123,"1"]}}', Decision.UNKNOWN),
    (b"[" * 6000 + b"]" * 6000, Decision.UNKNOWN),
    (b"\xff", Decision.UNKNOWN),
])
def test_strict_response_contract(body, decision):
    result = parse_response(body)
    assert result.decision is decision
    assert "sensitive" not in result.reason


atom = st.none() | st.booleans() | st.integers() | st.floats() | st.text(max_size=25)
json_data = st.recursive(atom, lambda items: st.lists(items, max_size=5)
                         | st.dictionaries(st.text(max_size=12), items, max_size=5), max_leaves=20)


@given(json_data)
def test_arbitrary_structures_do_not_authorize(value):
    assert parse_response(payload(value, "unsupported")).decision is Decision.UNKNOWN
    result = parse_response(payload(value))
    if result.decision is Decision.CLEAR:
        assert isinstance(value, list) and len(value) == 2 and type(value[0]) in (int, float)
        assert 93 <= value[0] <= 128 and isinstance(value[1], str)
        assert Decimal(value[1]) == 1
    assert len(result.reason) < 80


@pytest.mark.parametrize(("timestamp", "decision"), [
    (93, Decision.CLEAR), (128, Decision.CLEAR), (92.99, Decision.UNKNOWN), (128.01, Decision.UNKNOWN),
])
def test_timestamp_skew_boundaries(timestamp, decision):
    assert parse_response(payload([timestamp, "1"])).decision is decision


@given(st.integers(min_value=-10**25, max_value=10**25), st.booleans())
@example(10**25, True)
def test_decimal_equality_is_exact(n, vector):
    text = f"{n}e-25"
    sample = [123, text]
    body = payload([{"metric": {}, "value": sample}], "vector") if vector else payload(sample)
    expected = {10**25: Decision.CLEAR, 0: Decision.BLOCKED}.get(n, Decision.UNKNOWN)
    assert parse_response(body).decision is expected


@given(json_data.filter(lambda value: type(value) not in (int, float))
       | st.floats(allow_nan=True, allow_infinity=True).filter(lambda value: not 0 <= value <= 253402300799))
def test_invalid_timestamps_cannot_authorize(value):
    assert parse_response(payload([value, "1"])).decision is Decision.UNKNOWN


@given(st.binary(max_size=MAX_BODY))
def test_malformed_bytes_fail_with_bounded_diagnostics(body):
    result = parse_response(b"\xff" + body)
    assert result.decision is Decision.UNKNOWN
    assert result.reason == "invalid response"


@given(st.sampled_from(tuple(asdict(POLICY))))
def test_enabled_policy_requires_all_fields(field):
    policy = asdict(POLICY)
    del policy[field]
    with pytest.raises(config.ConfigError):
        config.Config.from_dict({"external": {"enabled": True, "policies": [policy]}})


@given(st.floats(), st.floats(), st.floats())
@example(5, 5, 20)
@example(5, 1, 6)
@example(5, float("nan"), 12)
@example(5, 1, float("inf"))
@example(5, 1, 12)
def test_timing_validation(interval, timeout, lease):
    policy = replace(POLICY, poll_interval_seconds=interval, request_timeout_seconds=timeout, max_lease_seconds=lease)
    raw = {"external": {"enabled": True, "policies": [asdict(policy)]}}
    if 0.1 <= timeout < interval and interval + timeout < lease <= 3600:
        assert config.Config.from_dict(raw).external.policies == (policy,)
    else:
        with pytest.raises(config.ConfigError):
            config.Config.from_dict(raw)


@pytest.mark.parametrize("policies", [[], [POLICY] * 2, [replace(POLICY, name=str(i)) for i in range(MAX_POLICIES + 1)]])
def test_invalid_policy_sets(policies):
    with pytest.raises(config.ConfigError):
        config.Config.from_dict({"external": {"enabled": True, "policies": [asdict(p) for p in policies]}})


@pytest.mark.parametrize("url", [
    "https://user:secret@example/api/v1/query", "file:///api/v1/query", "https://example/api/v1/query?q=bad",
    "https://example/api/v1/query#bad", "https://example\n/api/v1/query", "https://example:99999/api/v1/query",
    "https://example/../query", "https://example//api/v1/query",
])
def test_url_validation(url):
    with pytest.raises(config.ConfigError):
        config.Config.from_dict({"external": {"enabled": True, "policies": [asdict(replace(POLICY, url=url))]}})


def test_config_round_trip(tmp_path):
    cfg = config.Config.from_dict({"external": {"enabled": True, "policies": [asdict(POLICY)]}})
    config.save(cfg, tmp_path / "config.toml")
    assert config.load(tmp_path / "config.toml") == cfg
    assert config.Config.from_dict(cfg.to_dict()) == cfg


@pytest.mark.parametrize(("status", "encoding", "body", "closed"), [
    (200, "identity", payload([123, "1"]), False),
    (200, "", payload([123, "0"]), False),
    (302, "", payload([123, "1"]), True),
    (200, "gzip", payload([123, "1"]), True),
    (200, "", b" " * (MAX_BODY + 1), True),
    (200, "", b"invalid", True),
])
def test_transport_options_and_response_cleanup(status, encoding, body, closed):
    pool = Mock()
    response = pool.request.return_value
    response.status = status
    response.headers = HTTPHeaderDict({"Content-Encoding": encoding}) if encoding else HTTPHeaderDict()
    response.read.return_value = body
    provider = Prometheus(POLICY, pool, wall_clock=lambda: 123)
    result = provider.query()
    args, kwargs = pool.request.call_args
    assert args == ("GET", POLICY.url)
    assert kwargs["fields"] == {"query": POLICY.query}
    assert kwargs["headers"]["Accept-Encoding"] == "identity"
    assert kwargs["redirect"] is kwargs["retries"] is kwargs["preload_content"] is kwargs["decode_content"] is False
    assert kwargs["timeout"].connect_timeout == kwargs["timeout"].read_timeout == kwargs["pool_timeout"] == 1
    if status == 200 and encoding != "gzip":
        response.read.assert_called_once_with(MAX_BODY + 1, decode_content=False)
    else:
        response.read.assert_not_called()
    assert response.close.called == closed
    assert response.connection.close.called == closed
    response.release_conn.assert_called_once()
    assert (result.decision is Decision.UNKNOWN) == closed
    provider.close()
    pool.clear.assert_called_once()


def test_tls_context_and_tls_failure(monkeypatch, caplog):
    manager = Mock()
    monkeypatch.setattr("urllib3.PoolManager", manager)
    manager.return_value.request.side_effect = SSLError("remote detail that must stay private")
    provider = Prometheus(POLICY)
    context = manager.call_args.kwargs["ssl_context"]
    assert context.verify_mode == ssl.CERT_REQUIRED and context.check_hostname
    assert provider.query().decision is Decision.UNKNOWN
    assert "remote detail" not in repr(provider.query()) + caplog.text


def test_read_timeout_closes_response_before_release():
    pool = Mock()
    response = pool.request.return_value
    response.status = 200
    response.headers = HTTPHeaderDict()
    response.read.side_effect = ReadTimeoutError(pool, POLICY.url, "read did not finish")
    assert Prometheus(POLICY, pool).query().decision is Decision.UNKNOWN
    assert [call[0] for call in response.mock_calls][-3:] == ["close", "connection.close", "release_conn"]


def test_http_integration_uses_path_prefix_and_encodes_query(monkeypatch):
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append((self.path, self.headers["Accept-Encoding"]))
            body = payload([123, "1"])
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, _format, *_args):
            pass

    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        # A proxy-aware client would attempt to connect to the closed local port.
        monkeypatch.setenv("http_proxy", "http://127.0.0.1:1")
        monkeypatch.setenv("no_proxy", "")
        server.timeout = 3
        worker = Thread(target=server.handle_request, daemon=True)
        worker.start()
        expression = 'metric{label="x&y"} > bool 1'
        policy = replace(POLICY, url=f"http://127.0.0.1:{server.server_port}/metrics", query=expression)
        provider = Prometheus(policy, wall_clock=lambda: 123)
        try:
            assert provider.query().decision is Decision.CLEAR
        finally:
            provider.close()
            worker.join(4)
        [(url, encoding)] = seen
        assert urlsplit(url).path == "/metrics/api/v1/query"
        assert parse_qs(urlsplit(url).query) == {"query": [expression]}
        assert encoding == "identity"


@pytest.mark.parametrize("version", [None, "1.26.20", "2.7.0"])
def test_missing_or_incompatible_dependency_is_reported(monkeypatch, version):
    if version is None:
        monkeypatch.setitem(sys.modules, "urllib3", None)
    else:
        monkeypatch.setattr("urllib3.__version__", version)
    workers = PollWorkers((POLICY,), lambda _callback: None)
    workers.finish = handler = Mock()
    poll = Poll(POLICY.name, 1, 0, 1)
    try:
        assert workers.request(poll)
        assert handler.call_args.args[1].decision is Decision.UNKNOWN
        assert "urllib3" in handler.call_args.args[1].reason
    finally:
        workers.close()


def test_worker_cannot_be_replaced_during_or_after_blocked_query(monkeypatch):
    entered, release, closed = Event(), Event(), Event()
    queue = Queue()
    provider = Mock()

    def query():
        entered.set()
        assert release.wait(5)
        return parse_response(payload([123, "1"]))

    provider.query.side_effect = query
    provider.close.side_effect = closed.set
    monkeypatch.setattr("sparehash.external_policy.Prometheus", lambda _policy: provider)
    workers = PollWorkers((POLICY,), queue.put)
    try:
        assert workers.request(Poll(POLICY.name, 1, 0, 1))
        assert entered.wait(5)
        assert not workers.request(Poll(POLICY.name, 2, 2, 3))
        workers.close()
        assert not closed.is_set()
        assert not workers.request(Poll(POLICY.name, 3, 4, 5))
    finally:
        release.set()
        workers.close()
    assert closed.wait(5)
    assert queue.empty()
