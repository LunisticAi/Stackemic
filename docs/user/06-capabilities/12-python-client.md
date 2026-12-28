# Python Client

Call your endpoints from Python. Code that shares the application runtime can
call the stack in process. Other processes use the HTTP client against a running
backend.

## Call a running backend

Run `uv add 'stackemic[starlette,http]' uvicorn`. This demo is public:

```python title="app.py"
from stackemic import BaseModel, SchemaManagementConfig, Session, Stack, Stackemic
from stackemic.databases import SQLite

class User(Stack(BaseModel)):
    __tablename__ = "users"

    name: str

    def post(self, name: str):
        user = User(name=name)
        Session.add(user)
        Session.flush()
        return user

    def get(self):
        return Session.query(User).all()

api = Stackemic(
    "users-app",
    stacks=[User],
    database=SQLite("users.db"),
    prefix="/api",
    mode="dev",
    schema_management=SchemaManagementConfig(mode="bootstrap"),
    policy_defaults={"auth": False},
)
```

```python title="client.py"
from app import User
from stackemic import Stack
from stackemic.client import over_http

client_url = "http://127.0.0.1:8000/api"
client = over_http(Stack, User, base_url=client_url)

ada = client.post(name="Ada")
print(type(ada).__name__, ada["name"])
print([user["name"] for user in client.user.get()])
```

Run `uvicorn app:api.app`, then `python client.py`:

```text
dict Ada
['Ada']
```

Routes come from the classes that you pass, not from the server. So `base_url`
includes the application `prefix`, or calls get `404`.

## Call the stack in process

`api.stack(User)` makes no HTTP request and returns model objects. It needs a
running application lifespan.

```python title="local.py"
from app import User, api
from stackemic.tooling.testing.helpers import LifespanTestClient

with LifespanTestClient(api.app):  # starts and stops the application
    user = api.stack(User).post(name="Grace")
    print(type(user).__name__, user.name)
```

```text
User Grace
```

| You are in | Use |
| --- | --- |
| Synchronous code | `api.stack(User).post(name="Ada")` |
| Async code | `await api.astack(User).post(name="Ada")` |
| An endpoint | Forward `self`: `User.get(self)` |

These calls get the `Session`, context, policies and autocommit of HTTP. An
endpoint that requires sign-in needs `principal=`, on `stack` or `astack`. Without `policy_defaults`, every endpoint requires sign-in.

```python
# add to User
@GET("me", auth=True)  # GET comes from stackemic
def me(self):
    return {"signed_in": True}

# inside the with block of local.py
from types import SimpleNamespace

api.stack(User).me()  # PermissionDeniedError: Authentication required
ada = SimpleNamespace(id="ada")  # stands for your user
api.stack(User, principal=ada).me()  # {'signed_in': True}
```

## Choose what the client contains

| Your class | Call |
| --- | --- |
| `class User(Stack(BaseModel))` | `over_http(Stack, User, ...)` |
| `class Notes(Stack(Note))`, with `Note` a model | `over_http(lambda: Notes, ...)` |

For `Notes`, the other form finds no method or calls wrong paths.

| Subject | Rule |
| --- | --- |
| Method | `client.get()` if one class has `get`. `client.user.get()` always (snake case). No private methods |
| Arguments | Keywords only, path parameters too |
| Sent as | `GET`, `DELETE`: query. Else: JSON body |
| Result | JSON values. `str` for other content, even binary. `None` for `204` or an empty body |

For file downloads, event streams and WebSockets, use `httpx`.

## Handle errors

```python
# add to client.py
from stackemic.client import StackemicHttpError

try:
    client.post()
except StackemicHttpError as error:
    print(error.status, error.code)
    print(error.field_errors[0]["field"])
```

```text
422 missing_required_parameters
name
```

| Exception | Raised for | Own fields |
| --- | --- | --- |
| `StackemicHttpError` | 4xx, 5xx | `status`, `body`, `headers`, `detail`, `code`, `message`, `details`, `field_errors`, `retryable`, `is_client_error`, `is_server_error`, `is_rate_limited` |
| `StackemicTimeoutError` | Timeout | `timeout` |
| `StackemicNetworkError` | Transport failure | `cause` |
| `StackemicStartupTimeoutError` | Startup wait ends | `timeout`, `cause`, `code` |
| `StackemicStartupFailedError` | Backend cannot start | A `StackemicHttpError` |

All have `url`, `method`, `endpoint_id`; all but the startup timeout have
`attempt`. `retryable` marks a temporary error, such as `database_busy`.

## Wait for the backend to start

A call waits up to `startup_timeout` seconds for a starting backend.

| Outcome | Client action |
| --- | --- |
| `503 runtime_not_ready` | Waits (`Retry-After`), sends again |
| Connection refused | Waits, sends again, for every method |
| Other network error | Same. `POST`, `PATCH` need the [server flag and key factory](#retry-a-failed-call) |
| `503 runtime_startup_failed` | Raises at once. Read the backend log |

These waits use no `retry_attempts`, and `on_error` sees only the final error.

## Retry a failed call

Retries cover `retry_statuses`, timeouts and network failures. The delay
doubles and varies by 25%.

```python
# add to client.py
from uuid import uuid4

from stackemic.client import StackemicClientOptions

# POST and PATCH need all four
writes = StackemicClientOptions(
    retry_attempts=3,
    retry_methods={"POST"},
    server_idempotency_supported=True,  # the server removes duplicates
    idempotency_key_factory=lambda request: str(uuid4()),
)
client = over_http(Stack, User, base_url=client_url, options=writes)
print(client.post(name="Bo")["name"])  # Bo
```

One key covers all attempts. The server needs
[Idempotency](../07-plugins/05-idempotency.md).

## Add headers and log calls

```python
# add to client.py
def trace(request):
    request.headers["x-trace"] = "t-1"

def log(response):
    print(response.request.method, response.status)

hooks = StackemicClientOptions(before_request=trace, after_response=log)
over_http(Stack, User, base_url=client_url, options=hooks).user.get()  # GET 200
```

| Hook | Its argument has |
| --- | --- |
| `before_request` | `method`, `url`, `endpoint_id`, `attempt`, `headers`, `body` |
| `after_response` | `request`, `status`, `headers`, `body`, `elapsed_ms` |
| `on_error` | `request`, `error`, `will_retry` |

`before_request` can change `headers` and `body`. `after_response` runs only on
success.

## All settings

`over_http` takes `base_url`, `options`, `auth`, `headers` and `transport`.
It needs a `base_url`, there or in `options`. `auth`, `headers` go to `httpx`.

To test without a server, pass a `LifespanTestClient` as `transport`, with
`base_url="http://testserver/api"`. It ignores `auth` and `headers`.
`httpx.ASGITransport` does not work.

| `StackemicClientOptions` | Default | Effect |
| --- | --- | --- |
| `base_url` | `""` | Server URL |
| `default_headers` | `{}` | Every request |
| `timeout` | `30.0` | Seconds per request |
| `allow_body_on_get` | `False` | `GET`, `DELETE` send a JSON body |
| `retry_attempts` | `0` | Retries after the first call |
| `retry_statuses` | `{429, 500, 502, 503, 504}` | Retried statuses |
| `retry_methods` | `GET`, `HEAD`, `OPTIONS`, `PUT`, `DELETE` | `None` means all |
| `server_idempotency_supported` | `False` | Allows write retries |
| `idempotency_key_factory` | `None` | Makes the `Idempotency-Key` |
| `base_delay` | `0.1` | First delay, seconds |
| `max_delay` | `1.5` | Longest delay, seconds |
| `startup_timeout` | `30.0` | `None` fails at once. Negative raises `ValueError` |
| `before_request`, `after_response`, `on_error` | `None` | [Hooks](#add-headers-and-log-calls) |

## Limits and failures

| You see | Why | Do this |
| --- | --- | --- |
| `AttributeError` on a call | No such method, or two classes have it | `client.<class>.<method>()` |
| `'_HttpNamespace' object is not callable` | Method named like its class (`Ping.ping`) | `client.ping.ping()` |
| `unavailable outside the Stackemic ASGI lifespan` | No running application | Start the lifespan |
| `cannot run on the application resource loop thread` | `api.stack` on the event loop | `await api.astack(...)` |

Next: [Share one report formatter](../02-tutorial/07-shared-report-service.md) or
[Publish endpoints through adapters](../03-guides/02-publish-endpoints.md).
