# Error mapping

Raise a Stackemic error to answer with a status and a code. Map the exceptions of your libraries with
`error_mappings` or `error_mapper`. Any other exception answers 500.

## Answer a failure with a status and a code

```python title="app.py" docs-check=imports extras=all
from stackemic import BaseModel, POST, Session, Stack, Stackemic
from stackemic.databases import SQLite
from stackemic.errors import ErrorDetail, StackemicError, ValidationError
from stackemic.schema import Integer, Mapped, String, mapped_column

class Workspace(Stack(BaseModel)):
    __tablename__ = "workspaces"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(80), unique=True)

    @POST(auth=False)  # public
    def create(self, name: str):
        if not name.strip():
            error = ErrorDetail("blank_name", "Enter a name", field_name="name")
            raise ValidationError("Invalid input", errors=[error])
        if name == "admin":
            raise StackemicError("Name is reserved", status=409, code="reserved_name")
        Session.add(Workspace(name=name))

api = Stackemic(
    "workspaces",
    stacks=[Workspace],
    database=SQLite("workspaces.db"),
    mode="dev",
    debug_errors=False,
    schema_management={"mode": "bootstrap"},
)
app = api.app
```

```python title="call.py"
from app import app
from stackemic.tooling.testing.helpers import LifespanTestClient

with LifespanTestClient(app) as client:
    for name in ("lab", " ", "admin", "lab"):  # one call for each outcome
        response = client.post("/workspaces/create", json={"name": name})
        print(response.status_code, response.json() and response.json()["detail"]["code"])
    response = client.post("/workspaces/create", json={"name": " "})
    print(response.json()["detail"]["details"]["errors"])  # field errors
```

Output without log lines. The second `lab` is an unhandled duplicate:

```text
201 None
422 validation_failed
409 reserved_name
500 internal_error
[{'code': 'blank_name', 'message': 'Enter a name', 'field': 'name'}]
```

## Read the error body

`detail` has `code`, `message`, `http_method`, `route`, and `method`. It can also have:



| Key | When |
| --- | --- |
| `details` | You pass `details={"current_revision": 7}`. |
| `details.errors` | Field errors: `{code, message, field}`. `field` can be nested (`setup.revision`). |
| `traceback` | Status 500 or higher with `debug_errors=True`. |



- `debug_errors` defaults to `True` with `mode="dev"`, else `False`. With `True`, an unhandled
  exception answers 500 `stackemic_error` with its message and traceback.
- With `False`, your own codes with status 500 or more, raised or mapped, show as `internal_error`.
- Generated validation errors never repeat the submitted value or your validator text.
- Put only client-safe data in `message` and `details`.
- Every HTTP response has an `X-Request-ID` header, which finds the server log. A client error
  has it in `.headers` (Python) or `.requestId` (TypeScript).

## Choose a public exception

Import them from `stackemic.errors`, not from `stackemic`. They keep status and code over HTTP, MCP,
CLI, and in-process calls.



| Exception | Status | Code |
| --- | ---: | --- |
| `NotFoundError` | 404 | `not_found` |
| `ConflictError` | 409 | `conflict` |
| `PermissionDeniedError` | 403 | `permission_denied` |
| `ValidationError` | 422 | `validation_failed` |
| `RateLimitError` | 429 | `rate_limited` |
| `RequestTimeoutError` | 503 | `request_timeout` |
| `ExecutionCancelledError` | 503 | `execution_cancelled` |
| `ConcurrencyLimitError` | 503 | `concurrency_limit_exceeded` |
| `DatabaseBusyError` | 503 | `database_busy` |
| `DatabasePoolExhaustedError` | 503 | `database_pool_exhausted` |



For your own codes, raise the base class
`StackemicError(message, status=500, code="stackemic_error", details=None)`.
`RateLimitError(retry_after=60)` also sets the header `Retry-After: 60` (seconds).

## Map the exceptions of a library

`error_mappings` gives a status to a class that has a `code`. `error_mapper` decides the rest. In `app.py`, also import `GET` and `ConflictError`:

```python title="app.py"
from sqlalchemy.exc import IntegrityError

class SdkError(Exception):  # from your SDK
    code = "configuration_error"
    message = "Set a region"
    details = {"setting": "region"}

    # add this method to Workspace
    @GET(auth=False)
    def region(self):
        raise SdkError()

def map_duplicate(exc, route):
    if isinstance(exc, IntegrityError) and route.owner == "Workspace":
        return ConflictError("A workspace with this name exists")
    return None

api = Stackemic(
    "workspaces",
    stacks=[Workspace],
    error_mappings={SdkError: {"status": 400}},
    error_mapper=map_duplicate,
    # other arguments as above
)
```

Replace the `with` block of `call.py`:

```python title="call.py"
with LifespanTestClient(app) as client:
    detail = client.get("/workspaces/region").json()["detail"]  # error_mappings
    print(detail["code"], detail["message"], detail["details"])
    for _ in range(2):  # error_mapper: the second call is a duplicate
        response = client.post("/workspaces/create", json={"name": "lab"})
    print(response.status_code, response.json()["detail"]["message"])
```

```text
configuration_error Set a region {'setting': 'region'}
409 A workspace with this name exists
```



| Rule of `error_mappings` | Value |
| --- | --- |
| Entry | An `Exception` class and `{"status": 400..599}`, no other key. |
| Class that applies | The nearest registered class in the MRO. |
| `code` | `exception.code`, a required non-empty string. |
| `message` | `exception.message`, else `str(exception)`. |
| `details` | `exception.details`, a mapping. Default `{}`. |
| Bad entry or a `StackemicError` subclass | Startup fails. |
| Bad `code`, `message`, or `details` | 500 `error_mapping_failed`. |



Do not register SQLAlchemy `IntegrityError`: the response would show its SQL text.

`error_mapper(exc, route)` returns a `StackemicError` or `None`. `route` has `http_method`, `path`,
`method_name`, and `owner`. If the function raises or returns another value, the caller gets 500
`error_mapper_failed`.

The first match wins. Constraint violations (unique, foreign key, check, not null) are
not in the database step:

```text
exception
  ├─ is a StackemicError ───────────▶ used as it is
  ├─ database busy, or pool full ───▶ database_busy, database_pool_exhausted
  ├─ class in error_mappings ───────▶ your status
  ├─ error_mapper returns an error ─▶ that error
  └─ none ──▶ request_timeout or execution_cancelled after a deadline or
              stop request, else a 500
```

Network, lease, and files errors have a `code`: use `error_mappings`. For
`JobIdempotencyConflict`, use `error_mapper`. Unmapped, all answer 500.

## Read an error in a client

Both generated HTTP clients raise `StackemicHttpError`:



| Error body | Python | TypeScript |
| --- | --- | --- |
| `detail.code` | `.code` | `.code` |
| `detail.message` | `.message` | `.serverMessage` |
| `detail.details` | `.details` (empty if absent) | `.details` (frozen) |
| `detail.details.errors` | `.field_errors` | `.fieldErrors` |
| `detail.details.retryable` is `true` | `.retryable` | `.retryable` |



Retry on `retryable`, not on a list of codes.

## Handle a failure inside a stream

A failure after the first item is mapped and redacted like any other:

- In process: the same typed exception.
- HTTP: a last `event: error` frame with `detail.code` and `detail.status`.
- MCP: a tool error. CLI: `CliInvocationError`. Peer call: `PeerCallError`.
- WebSocket: close code `4000 + status` for a status from 400 to 499, with the error code as
  reason, else `1011`. See [Streaming and WebSockets](../06-capabilities/09-streaming-and-websockets.md).

A yielded SSE frame string passes unchanged.

## Codes that Stackemic raises



| Status | Code | Cause |
| ---: | --- | --- |
| 400 | `idempotency_key_required`, `idempotency_key_too_long` | No key, or over 255 characters. |
| 404 | `download_file_not_found` | A `DownloadFile` result has no file. |
| 409 | `idempotency_key_conflict` | Key reused for another request. |
| 409 | `runtime_capability_unavailable` | An optional capability is not configured. |
| 422 | `missing_required_parameters`, `request_validation_failed` | Missing or wrong value. |
| 422 | `unknown_private_parameters` | Unknown private method argument. |
| 422 | `request_transport_mismatch`, `ambiguous_request_inputs` | Field in the wrong place (body, query, path), or in two. |
| 422 | `unsupported_request_annotation`, `request_payload_not_canonical` | Unusable type, or no JSON form. |
| 425 | `idempotency_request_in_progress` | The first request with this key still runs. |
| 429 | `endpoint_activation_limit` | Too many busy workspace services. |
| 503 | `runtime_not_ready`, `runtime_startup_failed` | Startup is not complete, or failed. |
| 503 | `endpoint_autostart_failed`, `_unavailable`, `_timeout`, `_conflict`, `_scope_invalid`, `_identity_missing` | Autostart service not usable. |
| 503 | `idempotency_backend_unavailable` | Idempotent endpoint without the idempotency plugin. |
| 500 | `idempotency_response_unavailable` | The response cannot be stored for replay. |
| 500 | `error_mapping_failed`, `error_mapper_failed` | Your mapping is at fault. |
| 500 | `internal_error` | Unhandled exception, or a hidden code (next list). |



With `debug_errors=False`, these show as `internal_error`: `stackemic_error`, `events_policy_failed`,
`explicit_commit_refused`, `serving_loop_write_refused`, `execution_scope_closed`,
`database_error_mapping_failed`, `sync_iterator_from_async_handler`, `error_policies_failed`. Plugin
codes are on the plugin pages, such as [Auth](../07-plugins/02-auth.md).

## Related guides

[Transport context and endpoint errors](../04-basics/05-transport-context-and-errors.md) and
[Troubleshooting](../09-operate/08-troubleshooting.md).
