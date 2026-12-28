# Logging

## Purpose and ownership

Every HTTP request gets a request ID and one `Request completed` log record. Both are on
by default. Use them to match a response that a caller reports with your server logs.

```text
request                    response
X-Request-ID: report-42 ─▶ x-request-id: report-42
                           │
                           └─▶ log record with request_id="report-42"
```

## Install

```bash
uv add 'stackemic[starlette]'  # includes stackemic-logging
uv add --dev httpx  # for the in-process test client on this page
```

## Configure

You choose the log level and the output with standard Python logging. `Logging(...)` sets
the request-log options. Here it also logs the start of each request.

```python title="app.py"
import logging

from stackemic import GET, BaseModel, Stack, Stackemic
from stackemic.databases import SQLite
from stackemic.plugins.logging import Logging

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")

class Reports(Stack(BaseModel)):
    @GET("latest")
    def latest(self):
        return {"report": "weekly"}

api = Stackemic(
    "request-logs",
    stacks=[Reports],
    database=SQLite(":memory:"),
    prefix="/api",
    plugins=[Logging(log_request_start=True)],
    policy_defaults={"auth": {"enabled": False, "required": False}},  # demo only: public routes
)
app = api.app
```

## Verify

Send a request ID, then read the records of the `stackemic.requests` logger. Save this as
`verify.py` and run `uv run python verify.py`:

```python title="verify.py"
import logging

from app import api
from stackemic.tooling.testing.helpers import LifespanTestClient

FIELDS = ("request_id", "method", "path", "route_owner", "route_method",
          "status_code", "duration_ms", "failure_code")
records = []

class Capture(logging.Handler):
    def emit(self, record):
        records.append(record)

logging.getLogger("stackemic.requests").addHandler(Capture())

with LifespanTestClient(api.app) as client:
    response = client.get("/api/reports/latest", headers={"X-Request-ID": "report-42"})
    print("x-request-id:", response.headers["x-request-id"])

for record in records:
    print(record.levelname, record.getMessage())
done = records[-1]
print({name: getattr(done, name) for name in FIELDS})
assert response.headers["x-request-id"] == "report-42"
assert done.getMessage() == "Request completed" and done.status_code == 200
print("verified")
```

The output, without the server logs:

```text
x-request-id: report-42
INFO Request started
INFO Request completed
{'request_id': 'report-42', 'method': 'GET', 'path': '/api/reports/latest',
 'route_owner': 'Reports', 'route_method': 'latest', 'status_code': 200,
 'duration_ms': 3.9, 'failure_code': None}
verified
```

### Read the fields

With standard logging, the fields are attributes of the `LogRecord`. A plain format string
shows only the message, so use a formatter or a log handler that reads them.



| Field | Value |
| --- | --- |
| `request_id` | The ID of the request |
| `method`, `path` | HTTP method and path |
| `route_id`, `route_owner`, `route_method` | The route, its class, and its method. Empty on a `404` |
| `status_code`, `duration_ms` | HTTP status and time in milliseconds |
| `failure_code` | Such as `unhandled_exception`, else `None` |
| `exception_type`, `exception_message` | Present only when the request has them |



The status sets the level: `INFO` below 400, `WARNING` for 4xx, `ERROR` for 5xx. Without
a logging configuration, Python prints only warnings and errors.

### Put the request ID in your own logs

In a method, ask for the ID of the current request:

```python
from stackemic.runtime.http.request_logging import get_request_id

# in class Reports
@GET("latest")
def latest(self):
    logging.getLogger("reports").warning("building report for %s", get_request_id())
    return {"report": "weekly"}
```

```text
WARNING reports: building report for report-42
```

### Write JSON lines

With `structlog`, `configure_logging()` writes each Stackemic record as one JSON line to
standard output. Run `uv add structlog`. In `app.py`, replace `logging.basicConfig(...)`,
or each record is printed twice:

```python
from stackemic.runtime.http.request_logging import configure_logging

configure_logging()  # options: level=logging.INFO, json_format=True
```

```text
{"method": "GET", "path": "/api/reports/latest", "event": "Request started",
 "request_id": "report-42", "level": "info", "logger": "stackemic.requests",
 "timestamp": "2026-12-23T15:24:40.520646Z"}
```

The line is wrapped here. The fields are then keys of this JSON, not `LogRecord`
attributes, so the record checks in `verify.py` do not apply.

### Change or turn off request logging

Without the plugin in `plugins=`, set the options on the application with
`request_logging`:

```python
# in Stackemic(...), instead of plugins=[...]:
#     request_logging={"log_request_start": True, "excluded_paths": {"/api/reports/latest"}},
```



| Option | Default | Effect |
| --- | --- | --- |
| `log_request_start` | `False` | Also logs `Request started` |
| `excluded_paths` | `/_stackemic/health`, `/_stackemic/ready`, `/openapi.json` | Exact paths with no log. Your set replaces the default. An empty set keeps the default |





| You write | Request logs | Request IDs |
| --- | --- | --- |
| Nothing | On | On |
| `request_logging=False` | Off | On |
| `plugins=[Logging(...)]` | On, with the plugin options. `request_logging` is ignored | On |
| `disabled_plugins=[Logging()]` | Off | On |



## Limits and failure behavior



| You see | Why | Do this |
| --- | --- | --- |
| `unexpected keyword argument 'level'` | `level` and `json_format` are not plugin options | Set them in Python logging or `configure_logging()` |
| Your request ID is replaced by a UUID | It must match `[A-Za-z0-9._:-]{1,128}` | Send a matching ID |
| No record for a CLI or Python call | Only HTTP requests are logged | Log in the method |
| An excluded path still has `x-request-id` | Exclusion stops the log only | Nothing |



- A request ID helps you search logs. It does not identify a user.
- Request bodies and authorization headers are not logged. Paths, exception messages, and
  your own log lines can hold secrets, so keep secrets out of URLs.
- Stackemic removes the credentials of a request from the log records that the request
  creates. With your own `structlog.stdlib.ProcessorFormatter`, add
  `stackemic.security.redaction.redact_rendered_log` as the last processor. This also
  covers tracebacks.
- Logging configuration applies to the whole process.
- Set retention outside Stackemic.

Next: [Observability](../09-operate/07-observability.md) for operations, and
[Audit](01-audit.md) to record business changes.
