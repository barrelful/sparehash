# External mining policies

SpareHash can require authorization from one or more Prometheus-compatible
instant queries in addition to its native safety checks. It starts with every
enabled policy unknown. Each policy must independently return a current
authorization before SpareHash can start or continue mining.

## Configuration

The feature defaults to disabled. Configure policies in `config.toml`, then
restart the controller to load them. Each restart starts with fresh observations.

```toml
[external]
enabled = true

[[external.policies]]
name = "available_memory"
url = "https://monitor.example.internal/prometheus"
query = '''
(
  node_memory_MemAvailable_bytes{job="node",instance="nas:9100"}
  / node_memory_MemTotal_bytes{job="node",instance="nas:9100"}
  > bool 0.20
)
and on (job, instance) (up{job="node",instance="nas:9100"} == 1)
and on (job, instance) (
  time() - timestamp(node_memory_MemAvailable_bytes{job="node",instance="nas:9100"}) < 30
)
and on (job, instance) (
  time() - timestamp(node_memory_MemTotal_bytes{job="node",instance="nas:9100"}) < 30
)
and on (job, instance) (
  count_over_time(node_memory_MemAvailable_bytes{job="node",instance="nas:9100"}[5m]) >= 18
)
and on (job, instance) (
  count_over_time(node_memory_MemTotal_bytes{job="node",instance="nas:9100"}[5m]) >= 18
)
'''
poll_interval_seconds = 10
request_timeout_seconds = 3
max_lease_seconds = 30

[[external.policies]]
name = "io_pressure"
url = "https://monitor.example.internal/prometheus"
query = 'rate(node_pressure_io_waiting_seconds_total{job="node",instance="nas:9100"}[5m]) < bool 0.05'
poll_interval_seconds = 10
request_timeout_seconds = 3
max_lease_seconds = 30
```

Define one to eight policies when enabled. Use distinct names of up to 32 ASCII
letters, digits, underscores or hyphens, beginning with a letter or digit.
Queries are limited to 4,096 characters. Specify every timing in seconds, from
0.1 to 3,600. The timeout must be shorter than the interval, and the sum of the
interval and timeout must be shorter than the lease.

The URL can point to the server, a path prefix, or the full `/api/v1/query`
endpoint. Prefix segments may contain ASCII letters, digits, dots, underscores,
tildes and hyphens. The client sends an encoded GET query parameter.
Use HTTPS with a certificate trusted by the controller's Python environment.
Explicit HTTP is available for trusted local networks. The client sends no
credentials and rejects embedded user information, URL parameters and fragments.
It uses no environment proxies, redirects, retries or compressed response bodies.
The existing controller service already allows outbound IPv4 and IPv6 sockets.

## Decisions and timing

The Prometheus API must return a successful instant vector with exactly one
ordinary float-valued sample, or a scalar. The sample value must be a numeric
string. Exactly `1` permits mining and exactly `0` denies it. Other values,
missing or multiple series, histograms, nonfinite numbers, malformed responses,
nonempty warnings or informational annotations, and transport failures yield
`UNKNOWN`. Both `BLOCKED` and `UNKNOWN` inhibit mining. Successful responses
are limited to 16 KiB. See the [Prometheus HTTP API](https://prometheus.io/docs/prometheus/latest/querying/api/).

The response's evaluation timestamp must be at most 30 seconds behind or 5 seconds
ahead of the controller's wall clock when validated. Each authorization expires
based on elapsed time since the request began, including time spent suspended.
The controller enforces its request deadline and lease expiry even when DNS or
HTTP stalls. It rejects late completions and revokes launch authorization before
using the ordinary miner stop and cleanup flow. A stuck policy worker cannot
consume the native monitoring or miner lifecycle workers.

`sparehash status` and `sparehash status --json` show each policy's state,
reason, observation age and remaining authorization. A status of `CLEAR` for one
policy still requires every other policy and native safety check to permit mining.

## Metric freshness

A recent evaluation timestamp can accompany old input samples because Prometheus
uses a lookback window. The memory example checks exporter availability with
`up`, checks each latest input's age with `time() - timestamp(...)`, and requires
at least 18 samples in five minutes using `count_over_time()`. Those thresholds
assume a 15-second scrape interval. A missed predicate removes the series and an
empty result inhibits mining. Adjust the window and thresholds for the scrape
schedule. A sample count can detect insufficient coverage but can still hide
clustered gaps. Select the intended target and ensure the expression returns
exactly one series.

PromQL's set operator `and` matches series by presence. A right-hand comparison
with `bool` still emits a series with value zero, so it leaves a matching
left-hand series in the result. In the memory example, only the authorization
comparison uses `bool`. The right-hand guards filter unsuccessful matches out.
Use independent SpareHash policies where that makes the authorization easier
to verify.

The pressure example is illustrative. For deployment, add matching availability,
timestamp and history guards to its input counter. `rate()` adjusts for counter
resets and extrapolates across the window, so review sample gaps and consider
filtering on `resets(counter[5m]) == 0` if a reset should invalidate the window.
The same temporal checks apply to sustained memory pressure and memory windows.
XMRig contributes to total CPU utilization, so that metric alone is a poor
mining gate.

## Deployment status

urllib3 is SpareHash's first runtime dependency. The locked development
environment supplies it, and Hypothesis remains development-only. Native v0.4
release archives bundle the locked production wheel in `runtime-deps.zip`;
application updates carry that dependency bundle with the application. Runtime
imports use isolated Python mode and fail closed if urllib3 cannot be loaded.

Only compatible pure Python wheels that Python can import directly from a ZIP
are supported. Native extensions, `.pth` startup hooks and wheels that require
installation-layout processing are rejected. The new native deployment has
not yet undergone fresh VM lifecycle validation; see the v0.4.0 release notes.
