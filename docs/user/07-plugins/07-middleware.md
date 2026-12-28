# Middleware

## Purpose and ownership

`Middleware` compresses HTTP responses with gzip, so large JSON and text responses use less
bandwidth. It does not change what your endpoints return.

```text
method returns JSON
        │
        ▼
client accepts gzip, and body is 500 bytes or more?
        ├─ yes ─▶ Content-Encoding: gzip
        └─ no  ─▶ sent as is
```

To add CORS or your own ASGI middleware, see [below](#add-your-own-middleware).

## Install

The plugin needs Starlette, which the `starlette` extra brings.

```bash
uv add 'stackemic[starlette]'  # includes stackemic-middleware
uv add --dev httpx  # for the in-process test client on this page
```

## Configure

Compression is off until you pass `compression=True`. Save this as `app.py`:

```python title="app.py"
from stackemic import GET, BaseModel, Stack, Stackemic
from stackemic.databases import SQLite
from stackemic.plugins.middleware import Middleware

class Reports(Stack(BaseModel)):
    @GET("large")
    def large(self):
        return {"message": "x" * 2000}

    @GET("small")
    def small(self):
        return {"ok": True}

api = Stackemic(
    "compressed-reports",
    stacks=[Reports],
    database=SQLite(":memory:"),
    prefix="/api",
    plugins=[Middleware(compression=True)],
    policy_defaults={"auth": {"enabled": False, "required": False}},  # demo only: public routes
)
app = api.app
```



| Option (keyword only) | Default | Effect |
| --- | --- | --- |
| `compression: bool` | `False` | `True` adds Starlette's `GZipMiddleware` |
| `gzip_minimum_size: int` | `500` | Smallest body, in bytes, that is compressed. The value is not checked |



## Verify

Ask for the large route with and without gzip, then for the small route. Save this as
`verify.py` and run `uv run python verify.py`:

```python title="verify.py"
from app import api
from stackemic.tooling.testing.helpers import LifespanTestClient

with LifespanTestClient(api.app) as client:
    def get(path, accept="gzip"):
        response = client.get(path, headers={"Accept-Encoding": accept})
        headers = response.headers
        print(path, accept, "->", headers.get("content-encoding"), headers["content-length"],
              "vary=" + str(headers.get("vary")))
        return response

    compressed = get("/api/reports/large")
    plain = get("/api/reports/large", "identity")
    small = get("/api/reports/small")
    assert compressed.headers["content-encoding"] == "gzip"
    assert "content-encoding" not in plain.headers
    assert "content-encoding" not in small.headers
    assert compressed.json() == plain.json() == {"message": "x" * 2000}
print("verified")
```

```text
/api/reports/large gzip -> gzip 48 vary=Accept-Encoding
/api/reports/large identity -> None 2014 vary=Accept-Encoding
/api/reports/small gzip -> None 11 vary=None
verified
```

The large body travels as 48 bytes instead of 2014. The client decompresses it, so
`.json()` is the same. Against a running server, use
`curl -i --compressed http://127.0.0.1:8000/api/reports/large`.

### Add your own middleware

This is an argument of `Stackemic`, not of the plugin. Pass `(class, options)` pairs to
`middlewares`:

```python
# in app.py, above api
class ServerName:
    def __init__(self, app, name):
        self.app, self.name = app, name

    async def __call__(self, scope, receive, send):
        async def add_header(message):
            if message["type"] == "http.response.start":
                header = (b"x-server", self.name.encode())
                message["headers"] = [*message["headers"], header]
            await send(message)

        await self.app(scope, receive, add_header if scope["type"] == "http" else send)

# in Stackemic(...):
#     middlewares=[(ServerName, {"name": "reports-1"})],
```

```python
# in verify.py, inside the `with` block
response = client.get("/api/reports/small")
print(response.headers["x-server"], response.json())
```

```text
reports-1 {'ok': True}
```

The last pair in the list sees the request first. Starlette middleware classes work the
same way. For example, this sets a gzip level, which the plugin does not offer:

```python
from starlette.middleware.gzip import GZipMiddleware

# in Stackemic(...), instead of the Middleware plugin:
#     middlewares=[(GZipMiddleware, {"minimum_size": 500, "compresslevel": 5})],
```

CORS has its own argument, `cors=`. See [Security](../09-operate/02-security.md).

## Limits and failure behavior



| You see | Why | Do this |
| --- | --- | --- |
| `Middleware(compression=True) requires the optional Starlette dependency. Install stackemic-middleware[compression].` | Starlette is not installed | `uv add 'stackemic-middleware[compression]'` |
| `` `middlewares` must be an iterable of (middleware_class, options_dict) tuples. `` | An entry is not a pair | Write `(Class, {})` |
| `middleware_class must be a class.` | The first item is not a class | Pass the class |
| `middleware options must be a dict.` | The second item is not a dict | Pass `{}` or options |



- Only HTTP responses are compressed, not CLI output or direct Python results.
- Skipped: already encoded responses, `206` partial responses, `text/event-stream`, and
  compressed types such as images, audio, video, and ZIP files.
- A small streamed response can still be compressed.
- The plugin has no compression level and no per-route exclusion.
- Compression uses CPU. Do not compress a response that mixes secrets with text an
  attacker controls.

To turn the plugin off for part of an application, see
[Configure plugin activation and scope](../03-guides/01-plugin-activation.md).
