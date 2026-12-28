# Telemetry

## Purpose and ownership

`Telemetry` makes an OpenTelemetry span and metrics for each request. Use it to find slow endpoints and to
count failures. You configure where the data goes: the plugin installs no provider or exporter.

```text
request ──▶ span "GET latest" ──────────────────────▶ response
            ├─ span "build_report"   your @traced function
            └─ metrics stackemic.requests, .request.duration
```

## Install

```bash
uv add 'stackemic[starlette]' stackemic-telemetry
uv add --dev httpx  # for the in-process test client on this page
```

The package brings the OpenTelemetry SDK and OTLP exporter. A collector is an external deployment
dependency: the plugin does not start it.

## Configure

Set the providers, then add `Telemetry()`.

```python title="app.py"
from opentelemetry import metrics, trace
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import InMemoryMetricReader
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from stackemic import GET, BaseModel, Stack, Stackemic
from stackemic.databases import SQLite
from stackemic.plugins.telemetry import Telemetry, add_span_attribute, traced

# Your providers, in memory here
spans = InMemorySpanExporter()
tracer_provider = TracerProvider()
tracer_provider.add_span_processor(SimpleSpanProcessor(spans))
trace.set_tracer_provider(tracer_provider)
metric_reader = InMemoryMetricReader()
metrics.set_meter_provider(MeterProvider(metric_readers=[metric_reader]))

@traced("build_report")  # a child span
def build_report():
    return {"report": "weekly"}

class Reports(Stack(BaseModel)):
    @GET("latest")
    def latest(self):
        add_span_attribute("report.kind", "weekly")
        return build_report()

api = Stackemic(
    "instrumented-reports",
    stacks=[Reports],
    database=SQLite(":memory:"),
    prefix="/api",
    plugins=[Telemetry()],
    policy_defaults={"auth": {"enabled": False, "required": False}},  # demo only: public routes
)
app = api.app
```

## Verify

```python title="verify.py"
from app import api, metric_reader, spans
from stackemic.tooling.testing.helpers import LifespanTestClient

with LifespanTestClient(api.app) as client:
    reply = client.get("/api/reports/latest")

finished = spans.get_finished_spans()
for span in finished:
    print("span  ", span.name, span.status.status_code.name)
request = finished[-1]
for key in ("stackemic.route_path", "report.kind"):
    print("      ", key, "=", request.attributes[key])

data = metric_reader.get_metrics_data()
for resource in data.resource_metrics:
    for scope in resource.scope_metrics:
        for metric in scope.metrics:
            print("metric", metric.name)

assert reply.json() == {"report": "weekly"}
assert [span.name for span in finished] == ["build_report", "GET latest"]
assert finished[0].parent.span_id == request.context.span_id
print("request span and metrics verified")
```

```bash
uv run python verify.py
```

The output, without the log lines:

```text
span   build_report OK
span   GET latest OK
       stackemic.route_path = /api/reports/latest
       report.kind = weekly
metric stackemic.requests.active
metric stackemic.requests
metric stackemic.request.duration
request span and metrics verified
```

## Add detail to a span

`span_attributes` copies arguments to the request span. Each value is an argument name or a function
`(args, kwargs)`. Write it under the route decorator. In `app.py`:

```python
from stackemic.plugins.telemetry import add_span_event, get_current_trace_id, metered, span_attributes, timed

@metered("reports.built")  # counts calls
@timed("reports.build_seconds")  # measures duration
def render(report_id):
    return f"report {report_id}"
```

Add this route to `Reports`:

```python
    @GET("{report_id}")
    @span_attributes(report_id="report_id", id_length=lambda args, kwargs: len(kwargs["report_id"]))
    def read(self, report_id: str):
        add_span_event("rendering", {"format": "text"})
        return {"body": render(report_id), "trace_id": get_current_trace_id()}
```

`GET /api/reports/q3` answers, with a new trace id each time:

```text
{'body': 'report q3', 'trace_id': '5c2f49881aa96b9c6c77a22fe943e9db'}
```

Span `GET read` has `report_id="q3"`, `id_length=2`, and event `rendering`.



| Decorator | Makes | Defaults |
| --- | --- | --- |
| `traced(name)` | A child span for each call. An exception marks it `ERROR`. | `name`: the qualified function name. Also `kind`, `attributes`, `record_exception=True`, `set_status_on_exception=True`. |
| `metered(name)` | A counter | `<function>_calls`, `unit="1"`, `description`, `attributes` |
| `timed(name)` | A histogram | `<function>_duration`, `unit="s"`, `description`, `attributes`. `buckets` is ignored: set buckets in the SDK. |
| `span_attributes(**sources)` | Attributes on the current span | A name that is not a keyword argument is skipped |



Put `traced`, `metered`, and `timed` on `def` functions only. On an `async def` function, the span and the
duration end before the work runs.



| Call on the current span | Returns outside a recorded span |
| --- | --- |
| `get_current_span()`, `get_current_trace_id()`, `get_current_span_id()` | `None` |
| `get_trace_context()`: `trace_id`, `span_id`, `trace_flags` | A dict of `None` values |
| `add_span_attribute(key, value)`, `add_span_attributes(dict)` | `False` |
| `add_span_event(name, attributes, timestamp)` | `False` |
| `set_span_status("ok" or "error", description)` | `False` |
| `record_exception(exception, attributes, escaped)` | `False` |



## Send data to a collector

In `app.py`, replace the `add_span_processor` line and the `metric_reader =` line with these. The exporters read
the `OTEL_EXPORTER_OTLP_*` variables:

```python
from opentelemetry.exporter.otlp.proto.grpc.metric_exporter import OTLPMetricExporter
from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
from opentelemetry.sdk.trace.export import BatchSpanProcessor

tracer_provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
metric_reader = PeriodicExportingMetricReader(OTLPMetricExporter())
```

## Make readiness depend on telemetry

With `required=True`, `/_stackemic/ready` checks the collector and health URLs:

```python
Telemetry(required=True, collector_endpoint="http://127.0.0.1:1")  # nothing listens here
```

```text
503 {"ok":false,"code":"plugin_readiness_failed", ...}
```

The collector check only opens a TCP connection, so it does not prove that data arrives. The route exists when runtime tools enable health, as in `mode="dev"`.

## Options



| `Telemetry` argument | Default | Effect |
| --- | --- | --- |
| `enabled` | `True` | `False` turns off the request spans and metrics |
| `required` | `False` | Fail startup without OpenTelemetry, and add the readiness check |
| `trace_requests` | `True` | Make a span for each request |
| `metrics_enabled` | `True` | Record the metrics below |
| `collector_endpoint` | `None` | Readiness only: an `http`, `https`, or `grpc` URL. Without it, `OTEL_EXPORTER_OTLP_ENDPOINT`. Without a port: 443 for `https`, else 4317. |
| `collector_timeout_seconds` | `1.0` | Time limit of the readiness checks |
| `required_health_urls` | `()` | Readiness only: URLs that must answer `200` |



The package also exports `OTEL_AVAILABLE` and the internal `Instrumentor`.

## What Stackemic records

The request span is `<METHOD> <endpoint>`. Its attributes are `http.method`, `stackemic.endpoint`,
`stackemic.route_id`, `stackemic.route_path`, `stackemic.application_id`, `stackemic.project_key`, and, when
present, `stackemic.activation.identity`. The built-in health, readiness, artifacts, devtools view, and runtime
routes get no span.

Request metrics have the attributes `http.method`, `endpoint`, `application_id`, and, when present,
`project_key` and `activation.identity`.



| Metric | Type | Records |
| --- | --- | --- |
| `stackemic.requests` | counter | Requests |
| `stackemic.request.duration` | histogram (s) | Request time |
| `stackemic.requests.active` | up-down counter | Requests in progress |
| `stackemic.errors.by_failure_code` | counter | Failures by `failure_code`, such as `not_found` or `unhandled_exception` |
| `stackemic.server.errors` | counter | Responses with status 500 or more |
| `stackemic.internal_surface.failures` | counter | Failures of internal routes |
| `stackemic.readiness.checks`, `.successes`, `.failures` | counter | Readiness results |
| `stackemic.embedding.texts`, `.tokens` | counter | Texts embedded, and tokens when the provider reports them |
| `stackemic.embedding.cache_hits`, `.cache_misses` | counter | Texts found, or not, in the cache |
| `stackemic.embedding.batch_duration` | histogram (s) | Time of one provider call |



Embedding metrics have `embedding` and `role` (`query` or `document`): see
[Embed text](../06-capabilities/18-embeddings.md).

## Limits and failure behavior



| You see | Why | Do this |
| --- | --- | --- |
| No spans or metrics arrive, and no error | No provider or exporter is set | Set them |
| A failed request has the span status `OK` | The request span does not record the failure | Alert on the error metrics |
| `set_span_status("error")` has no effect | On a request or `traced` span, a normal return sets `OK` | Use the error metrics, or raise in a `traced` function |
| `Telemetry is required but OpenTelemetry dependencies are unavailable.` | `required=True` without OpenTelemetry | Install the package |
| `plugin_readiness_failed` | A collector or health URL does not answer | Fix the connection |



Set providers once, also in merged applications. Keep secrets and personal data out of attributes, and keep
metric label values few.

## Next steps

- [Observability](../09-operate/07-observability.md): logs, health, and readiness.
