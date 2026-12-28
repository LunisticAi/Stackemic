# Swagger

The `SwaggerAdapter` publishes the OpenAPI document of your application, and a dashboard page, next to
your HTTP routes. Use it in development to read and try your API in a browser, or to give an OpenAPI tool
a live document.

## Purpose and ownership

The package contains Swagger UI 5.36.0 (Apache-2.0) and serves it itself. The page loads nothing from
a CDN.

The adapter is a mount beside your HTTP adapter. It runs no endpoint itself.

```text
your stacks ─▶ HTTP adapter ─────────────▶ /users/list
     │
     └─▶ OpenAPI document ─▶ guard ─▶ /_stackemic/swagger/openapi.json
                                      /_stackemic/swagger/   (page)
```

## Install

```bash
uv add 'stackemic[starlette]' stackemic-swagger
```

## Configure

Name `swagger` in `adapters`, beside the HTTP adapter:

```python title="app.py"
from stackemic import BaseModel, GET, Stack, Stackemic
from stackemic.databases import SQLite

class User(Stack(BaseModel)):
    __tablename__ = "users"

    @GET
    def list(self):
        return [{"name": "Ada"}]

api = Stackemic(
    "users-api",
    stacks=[User],
    database=SQLite(":memory:"),
    adapters=["starlette", "swagger"],
    mode="dev",  # turns the development tools on
)
app = api.app
```

Run it, then read the document from a second terminal:

```bash
uv run stackemic run app:app --reload
curl -s http://127.0.0.1:8000/_stackemic/swagger/openapi.json \
  | python -c 'import sys, json; d = json.load(sys.stdin); print(d["servers"], list(d["paths"]))'
```

```text
[{'url': '/'}] ['/users/list']
```

The route `/users/list` is closed to anonymous callers by default, and the dashboard does not change
that. See [Security](../09-operate/02-security.md) to sign users in.

A file database needs a schema first: see [Migrations and Recovery](../09-operate/04-migrations-and-recovery.md).

### Change the path and title

In `app.py`, pass an adapter object instead of the string:

```python
from stackemic.adapters.starlette import StarletteAdapter
from stackemic.adapters.swagger import SwaggerAdapter

# inside Stackemic(...)
adapters=[StarletteAdapter(), SwaggerAdapter(mount_path="/api-docs", title="Users")],
```

The page moves to `/api-docs/` and the document to `/api-docs/openapi.json`. The `prefix` of the
application changes the paths inside the document, not the mount path.

### Point the document at another host

The dashboard and OpenAPI tools send their requests to the server URL in the document. Set it when the API answers on
another host or port:

```python
# inside Stackemic(...)
adapters=[StarletteAdapter(), SwaggerAdapter(target_base_url="http://127.0.0.1:9000")],
```

```text
[{'url': 'http://127.0.0.1:9000'}] ['/users/list']
```

The server URL is the first of these that is set:

```text
target_base_url ─▶ Stackemic(runtime_origin=...) ─▶ servers in the document ─▶ "/"
```

The page sets its own `Content-Security-Policy`. It loads scripts and styles from its own server only,
and it can call its own server and the origin of `target_base_url` (else of `runtime_origin`). A target
on another origin must also allow the page with CORS.

### Options



| `SwaggerAdapter` argument | Default | Effect |
| --- | --- | --- |
| `mount_path` | `"/_stackemic/swagger"` | Path of the page and of `openapi.json`; starts with `/`, is not `/` |
| `target_base_url` | `None` | Server URL written in the document |
| `title` | `None`: `"<app name> API"` | Browser tab title of the page |



### Use it with FastAPI

Run `uv add 'stackemic[fastapi]'`, then use `FastAPIAdapter()` as the HTTP adapter. The adapter paths stay
the same; they are not FastAPI's `/docs`.

```python
from stackemic.adapters.fastapi import FastAPIAdapter

# inside Stackemic(...)
adapters=[FastAPIAdapter(), SwaggerAdapter()],
```

### Choose who can open it

The page and the document are development tools. `runtime_tools` decides; without it, `mode` does.



| Setting | Dashboard and document |
| --- | --- |
| `mode="dev"` | On, for loopback requests |
| `mode="prod"` | Off (`404`) |
| `mode="auto"` (default) | Reads `STACKEMIC_MODE`, `STACKEMIC_ENV`, `APP_ENV`, `ENV`; production if none is set, and in CI |
| `runtime_tools="dev"` or `"prod"` | That profile, whatever the `mode`; `"auto"` follows the `mode` |
| `runtime_tools={"prod": {...}}` | Changes the profile of one mode: `devtools`, `loopback`, `health` (bool), `tokens` (strings) |



A loopback request comes from a loopback address, has a loopback `Host` header, and has none of
`Forwarded`, `Via`, `X-Forwarded-For`, `X-Real-IP`, `X-Client-IP`. Other callers need a token. This change to `app.py` also needs `import os`:

```python
# inside Stackemic(...): a token instead of loopback access, in production
mode="prod",
runtime_tools={"prod": {"devtools": True, "loopback": False, "tokens": [os.environ["TOOLS_TOKEN"]]}},
```

Send it as `Authorization: Bearer <token>`. A browser does not add this header by itself.

### Find the dashboard of an installed application

```bash
stackemic tool swagger url users-api   # prints the mount path
stackemic tool swagger open users-api  # opens the page of a running server
```

Installing an application is described in [Adapter output contracts](../10-reference/14-adapter-outputs.md). To write
`openapi.json` without a server, use `stackemic openapi emit`
([Install, update, and uninstall the global tools](../01-start/02-global-tools.md)).

## Verify

Save `verify.py` beside `app.py` and run `uv run python verify.py`:

```python title="verify.py"
from app import api
from stackemic.tooling.testing.helpers import LifespanTestClient

with LifespanTestClient(api.app) as client:
    page = client.get("/_stackemic/swagger/")
    assert page.status_code == 200
    assert page.headers["content-type"].startswith("text/html")

    schema = client.get("/_stackemic/swagger/openapi.json")
    assert "/users/list" in schema.json()["paths"]

    assert client.get("/users/list").status_code == 403
print("swagger dashboard and openapi document verified")
```

It prints this line after its log lines:

```text
swagger dashboard and openapi document verified
```

## Limits and failure behavior



| You see | Why | Do this |
| --- | --- | --- |
| The page loads, but a request to another host fails | That host does not allow the page | Set `target_base_url`, and allow the page with CORS on the target |
| `404` `runtime_tools_disabled` | Development tools are off | Set `mode="dev"` or `runtime_tools` |
| `403` `runtime_tools_access_denied` | Not a loopback request, and no valid token | Call from the machine, or send a token |
| `503` `swagger_openapi_unavailable` | The generated OpenAPI file is missing or invalid | Restart the application |
| `SwaggerAdapter.mount_path must not be root '/'.` | `mount_path="/"` | Choose a sub-path |
| `SwaggerAdapter.mount_path must be an absolute path starting with '/'.` | Relative `mount_path` | Start it with `/` |
| `Unknown runtime environment value for ENV: ...` | `mode="auto"` cannot read the variable | Use `dev` or `prod`, or set `mode` |



After a Factory refresh (`await app.factories.refresh(Factory)`), the document shows the new routes at
the next load, when runtime artifacts are enabled. The adapter catalog of
[Use developer tools](../06-capabilities/13-developer-tools.md) shows `target_base_url` without credentials,
query, or fragment.

## Related guides

[Adapter output contracts](../10-reference/14-adapter-outputs.md) lists all adapter outputs.
[Runtime Tools and DevTools](../09-operate/09-runtime-tools.md) describes the development tools.
