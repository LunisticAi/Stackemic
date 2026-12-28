# FastAPI

## Purpose and ownership

FastAPI turns your endpoints into HTTP routes on a `FastAPI` application, `api.app`.
Use it when you want FastAPI routes, middleware, or an OpenAPI document in code.
It serves no WebSocket channels: for those, use [Starlette](01-starlette.md).

## Install

```bash
uv add 'stackemic[fastapi]'
uv add --dev httpx  # for the in-process test client on this page
```

## Configure

Pass `adapters=[FastAPIAdapter()]`. It replaces the default Starlette adapter and takes no options.

```python title="app.py"
from stackemic import GET, BaseModel, Session, Stack, Stackemic
from stackemic.adapters.fastapi import FastAPIAdapter
from stackemic.databases import SQLite

class Task(Stack(BaseModel)):
    __tablename__ = "tasks"

    id: int
    title: str

    @GET("count")
    def count(self):
        return {"tasks": Session.query(Task).count()}

api = Stackemic(
    "http-demo",
    stacks=[Task],
    database=SQLite(":memory:"),  # data is lost at exit
    prefix="/api",
    mode="dev",
    schema_management={"mode": "bootstrap"},
    adapters=[FastAPIAdapter()],
    policy_defaults={"auth": {"enabled": False, "required": False}},  # local demo only
)
app = api.app
```

Serve it with `uv run stackemic run app:app`. The call `curl localhost:8000/api/tasks/count` answers:

```json
{"tasks":0}
```

### Add native FastAPI code

`install_metrics(app, recorder)` calls `recorder` after each response. Add to `app.py`:

```python
from stackemic.adapters.fastapi import install_metrics

install_metrics(app, print)  # call it before the application starts

@app.get("/ping")  # a plain FastAPI route
def ping():
    return "pong"
```

A call to `/api/tasks/count`, then one to `/ping`, prints:

```text
{'method': 'GET', 'path': '/api/tasks/count', 'status': 200}
{'method': 'GET', 'path': '/ping', 'status': 200}
```

A native route such as `/ping` does not go through Stackemic. It gets no Stackemic validation, policies, or `Session`.

## Verify

Save `verify.py` beside `app.py` and run `uv run python verify.py`. It calls the application without a server:

```python title="verify.py"
from app import api
from stackemic.tooling.testing.helpers import LifespanTestClient

assert api.outputs["fastapi"].target is api.app

with LifespanTestClient(api.app) as client:
    print(type(api.app).__name__, client.get("/api/tasks/count").json())
    print("/api/tasks/count" in api.app.openapi()["paths"])  # the schema, in code
    print(client.get("/openapi.json").status_code)  # but no route serves it
print("fastapi verified")
```

It prints these lines between its log lines:

```text
FastAPI {'tasks': 0}
True
404
fastapi verified
```

There is no `/docs`, `/redoc`, or `/openapi.json`. For Swagger UI and an OpenAPI URL, add [Swagger](05-swagger.md).

## Limits and failure behavior



| You see | Why | Do this |
| --- | --- | --- |
| `NotImplementedError: FastAPIAdapter does not support WebSocket routes.` at startup | The application has a `@WEBSOCKET` endpoint | Use [Starlette](01-starlette.md) |
| `Only one ASGI adapter is supported; ...` | FastAPI and Starlette in one list | Keep one |
| `RuntimeError: Cannot add middleware after an application has started` | `install_metrics` ran too late | Call it at import time |
| `405` for `HEAD` | Only `GET` file downloads answer `HEAD` | Send `GET` |



- Plugin route middlewares and exception handlers apply to every endpoint route.
- A refresh of a [Factories and Artefacts](../05-composition/05-factories.md) replaces its routes and regenerates the OpenAPI document.
- [Use developer tools](../06-capabilities/13-developer-tools.md) shows the routes of this adapter, with their input schemas.

Next: [Starlette](01-starlette.md) compares the two HTTP adapters feature by feature.
