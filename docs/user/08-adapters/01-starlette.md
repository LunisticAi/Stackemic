# Starlette

## Purpose and ownership

Starlette turns your endpoints into HTTP routes and WebSocket channels on `api.app`.
It is the adapter you get when you do not pass `adapters`.
Run `api.app` with any ASGI server.

```text
HTTP client ───────┐     ┌───────────┐     ┌──────────────────┐     ┌──────────┐
                   ├────▶│  api.app  │────▶│ HTTP validation, │────▶│ your     │
WebSocket client ──┘     │ Starlette │     │ policies, session│     │ endpoint │
                         └───────────┘     └──────────────────┘     └──────────┘
```

## Install

```bash
uv add 'stackemic[starlette]'
uv add --dev httpx  # for the in-process test client on this page
```

## Configure

`StarletteAdapter()` takes no options. Pass it, or omit `adapters`: the result is the same.

```python title="app.py"
from stackemic import BaseModel, Session, Stack, Stackemic
from stackemic.adapters.starlette import StarletteAdapter
from stackemic.databases import SQLite
from stackemic.schema import Integer, Mapped, String, mapped_column

class Task(Stack(BaseModel)):
    """Manage saved tasks."""

    __tablename__ = "tasks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    title: Mapped[str] = mapped_column(String(200), nullable=False)

    def post(self, title) -> "Task":  # served as POST /api/tasks
        """Create one task."""
        row = Task(title=title)
        Session.add(row)
        Session.commit()
        return row

api = Stackemic(
    "http-demo",
    stacks=[Task],
    database=SQLite(":memory:"),  # data is lost at exit
    prefix="/api",
    mode="dev",
    schema_management={"mode": "bootstrap"},  # builds the tables at startup
    adapters=[StarletteAdapter()],
    policy_defaults={"auth": {"enabled": False, "required": False}},  # local demo only
)
app = api.app
```

To keep the data in a database file, see [Schema Lifecycle](../09-operate/05-schema-lifecycle.md).

### Run the server

```bash
uv run stackemic run app:app  # http://127.0.0.1:8000
```

In a second terminal:

```bash
curl -X POST localhost:8000/api/tasks -H 'content-type: application/json' \
  -d '{"title": "Buy oat milk"}'
```

```json
{"id":1,"title":"Buy oat milk","created_at":"2026-12-23T15:24:17.928551","updated_at":"2026-12-23T15:24:17.928559"}
```

### Add a WebSocket channel

Add the import, and the method to `Task`:

```python
from stackemic.websocket import WEBSOCKET, WebSocketConnection

@WEBSOCKET("echo")
async def echo(self, websocket: WebSocketConnection):
    await websocket.accept()
    await websocket.send_text((await websocket.receive_text()).upper())
```

Call it from a script beside `app.py`:

```python title="ws.py"
from app import api
from stackemic.tooling.testing.helpers import LifespanTestClient

with LifespanTestClient(api.app) as client:
    with client.websocket_connect("/api/tasks/echo") as socket:
        socket.send_text("hello")
        print(socket.receive_text())
```

```text
HELLO
```

### Choose between Starlette and FastAPI



| Your application needs | Starlette | [FastAPI](02-fastapi.md) |
| --- | --- | --- |
| HTTP endpoints and [File Uploads](../06-capabilities/03-file-uploads.md) | Yes | Yes |
| [Streaming and WebSockets](../06-capabilities/09-streaming-and-websockets.md): SSE streams | Yes | Yes |
| WebSocket channels | Yes | No: startup fails |
| `DownloadFile` responses with `Range` requests | Yes | Yes |
| `HEAD` requests | Every `GET` route | `GET` file downloads only |
| Route middlewares and exception handlers of [Plugins](../06-capabilities/00-plugins.md) | Yes | Yes |
| FastAPI routes, middleware, or `app.openapi()` | No | Yes |



Neither one serves `/docs` or `/openapi.json`. For an API browser, add [Swagger](05-swagger.md).

## Verify

Save `verify.py` beside `app.py` and run `uv run python verify.py`. It calls the application without a server:

```python title="verify.py"
from app import api
from stackemic.tooling.testing.helpers import LifespanTestClient

assert api.outputs["starlette"].target is api.app

with LifespanTestClient(api.app) as client:
    created = client.post("/api/tasks", json={"title": "Buy oat milk"})
    print(created.status_code, created.json()["title"])

    rejected = client.post("/api/tasks", json={})  # the endpoint does not run
    print(rejected.status_code, rejected.json()["detail"]["code"])

    assert created.status_code == 201 and rejected.status_code == 422
print("starlette success and validation failure verified")
```

It prints these lines between its log lines:

```text
201 Buy oat milk
422 missing_required_parameters
starlette success and validation failure verified
```

## Limits and failure behavior



| You see | Why | Do this |
| --- | --- | --- |
| `No default ASGI adapter is installed. ...` | You omitted `adapters` without this package | Run `uv add 'stackemic[starlette]'` |
| `Only one ASGI adapter is supported; ...` | Starlette and FastAPI in one list | Keep one |
| `404` on every endpoint route | `adapters` lists only non-ASGI adapters, such as MCP | Add `StarletteAdapter()` |



- A refresh of a [Factories and Artefacts](../05-composition/05-factories.md) replaces its routes in one commit. A request that already matched a route finishes with it.
- [Use developer tools](../06-capabilities/13-developer-tools.md) shows the routes and channels of this adapter, with their input schemas.

Next: [Publish endpoints through adapters](../03-guides/02-publish-endpoints.md) adds MCP tools and terminal commands to the same endpoints.
