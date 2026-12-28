# Endpoint decorators and autostart

Decorator options, on-demand services, and stream state. For basics, see
[Endpoints](../04-basics/02-endpoints.md).

```python title="app.py"
from stackemic import GET, POST, STREAM, BaseModel, Stack, Stackemic, Stream
from stackemic.databases import SQLite

class Worker:  # start() is required, stop() is optional; either can be async
    starts = 0

    def start(self):
        self.starts += 1

    def stop(self):
        print("worker stopped")

class Models(Stack(BaseModel)):
    __tablename__ = "models"
    __auth__ = False  # public; routes are closed by default
    name: str

    @GET("files/{model_id:path}")  # the converter keeps the slashes
    def file(self, model_id: str):
        return {"model_id": model_id}

    @POST(autostart="worker", response_status=202)  # route: /run
    def run(self, prompt: str):
        return {"prompt": Models.clean(self, prompt=prompt), "starts": self.ctx.worker.starts}

    def clean(self, prompt: str):  # no decorator: a private method, not a route
        return prompt.strip()

    @STREAM
    @GET  # server-sent events
    def count(self):
        for _ in range(2):
            Stream["total"] = Stream.get("total", 0) + 1
            yield {"total": Stream["total"]}

api = Stackemic(
    "models-app",
    stacks=[Models],
    database=SQLite(":memory:"),
    prefix="/api",
    ctx={"worker": Worker()},
    mode="dev",
)
```

```python title="call.py"
from app import api
from stackemic.tooling.testing.helpers import LifespanTestClient

with LifespanTestClient(api.app) as client:
    print(client.get("/api/models/files/org/base.bin").json())
    for prompt in [" a ", "b"]:
        response = client.post("/api/models/run", json={"prompt": prompt})
        print(response.status_code, response.json())
    print(client.get("/api/models/count").text, end="")
    for entry in client.get("/_stackemic/health").json()["activations"].values():
        print(entry["service"], entry["scope"], entry["status"])
```

`python call.py` prints this, without the log lines:

```text
{'model_id': 'org/base.bin'}
202 {'prompt': 'a', 'starts': 1}
202 {'prompt': 'b', 'starts': 1}
data: {"total": 1}

data: {"total": 2}

worker application ready
worker stopped
```

## Choose the decorator



| You write | Verb and route |
| --- | --- |
| A method named `get`, `post`, `put`, `patch`, or `delete` | That verb, stack path. No decorator; always an endpoint |
| `@GET`, `@POST`, `@PATCH`, `@PUT`, `@DELETE`, `@OPTIONS`, `@TRACE` | That verb, `/<method name>` |
| `@UPDATE` | Alias of `@PUT` |
| `@GET("by_id/{user_id}")` | Custom path; `""` is the stack path |
| `@GET("files/{model_id:path}")` | Starlette converter; argument, OpenAPI, clients, CLI use `model_id` |



`api.typer.application()` (CLI) and `api.fastmcp.server()` (MCP) include all managed routes;
to select them, see [Endpoint projections](13-endpoint-projections.md).

## Set options on a route

All HTTP decorators take these keywords.



| Option | Default | Values and effect |
| --- | --- | --- |
| `auth` | `None` | `False`: public. `True`: signed-in caller. Mapping: auth settings |
| `permissions` | `None` | Names declared in `Stackemic(access=...)`; the caller needs one |
| `validation` | `True` | `False` skips your `validation_policy`; type checks stay |
| `rate_limit` | `None` | `"30/min"`. Does nothing without a limiter: [Rate Limiting](../06-capabilities/07-rate-limiting.md) |
| `resilience` | `None` | `True`, `False`, or `{"timeout_seconds", "max_concurrency"}`: [Route Resilience](../06-capabilities/08-route-resilience.md) |
| `idempotency` | `None` | `True`, `False`, or `{"scope", "ttl_seconds"}`; POST, PATCH, PUT, DELETE, no streams: [Idempotency](../07-plugins/05-idempotency.md) |
| `events`, `audit` | `None` | `True` or `False`: [Audit](../07-plugins/01-audit.md) |
| `policies` | `None` | `{policy name: settings}`. The keywords above override the same name |
| `response_status` | By verb | Success status. POST: 201; DELETE with no body: 204; else 200 |
| `max_body_bytes` | Application limit (1 MiB) | Positive integer, for this route |
| `autostart` | `None` | Service name or list of names |
| `autostart_scope` | `"application"` | `root`, `application`, `tenant`, `workspace`, `principal` |
| `watcher`, `watchers` | `None` | A path or `Folder`, or `{name: target}`; not both: [Route Watcher](../06-capabilities/14-route-watcher.md) |
| `cache_ttl` | `None` | Metadata for generated clients. The server caches nothing: [Cache](../07-plugins/03-caching.md) |
| `query` | `None` | Mapping; the core does not read it |



To cap a body, add to `Models`:

```python
    @POST(max_body_bytes=20)
    def note(self, text: str):
        return text
```

A body over 20 bytes answers `413` `payload_too_large`.

## Document a route

These keywords override the docstring.

```python
    @GET(summary="List model files", tags=["models"])  # in Models
    def names(self):
        """Return the file names."""
        return []
```



| Option | Where it goes |
| --- | --- |
| `summary` | OpenAPI, CLI help, MCP tool description |
| `description` | CLI help, MCP tool description |
| `tags` | MCP tool tags |
| `deprecated` (`False`), `examples` (list), `returns`, `request_body_description`, `response_description` | Route metadata only; no adapter shows them |
| `external_docs`: `ExternalDocs(url, description="")` | Route metadata only |
| `doc`: `EndpointDoc(...)` or a mapping | Holds all of the above and `parameters`; replaces the other keywords |
| `operation_id` | Leave unset: with `mode="dev"`, startup fails with `runtime cache generation failed` |



Import both classes from `stackemic`.

## Use a method that is not a route

A public method with no decorator and no verb name, such as `clean`, is private:
it runs like an endpoint, but nothing exposes it.



| Topic | Rule |
| --- | --- |
| Callers | `Models.clean(self, ...)`, plugin bindings, `self.watchers.sync(call=...)` |
| Shape | Declares `self` first. `_names`, `staticmethod`, `classmethod`, and `property` are excluded |
| `Session.commit()` | Nested: flushes. Top-level: commits, and again at return |
| Deadline of a top-level call | Class `__resilience__ = {"timeout_seconds": 120}`, else `policy_defaults`, else `request_timeout_seconds` |
| At the deadline | `RequestTimeoutError`; `details` has `operation`, `timeout_seconds`, `execution` (`cancelled` or `detached`) |



A nested call starts no service: put `autostart` on the endpoint the client calls.

## Run work without an HTTP call



| Decorator | Runs | Rules and page |
| --- | --- | --- |
| `@watch("config/feed.json")`, `@watch(feed="a.json")`, `@watch(Folder("projects"))` | When files change | Only `self`. [Route Watcher](../06-capabilities/14-route-watcher.md) |
| `@job(schedule=None, queue=None, max_running=None)` | As a durable job | `async` only. [Durable Jobs](../06-capabilities/05-durable-jobs.md) |
| `@network(name=None, permission=None, scope=None, ttl_seconds=30.0)` | Under a lease, started by Stackemic | `async`, only `self`, `self.lease`; a direct call raises `RuntimeError`. [Network tasks and leases](../06-capabilities/17-network-tasks-and-leases.md) |
| `@WEBSOCKET(path)` or `@WS` | On a connection | [Streaming and WebSockets](../06-capabilities/09-streaming-and-websockets.md) |



`@watch`, `@job`, and `@network` exclude each other and HTTP decorators.

## Start a service on first use

`autostart` names a `ctx` service: above, two `run` calls start `worker` once. A list such as
`["worker", "metrics"]` starts in that order.

HTTP, MCP, CLI, and Python calls start it. Application startup does not. In an installed
application, call these endpoints through HTTP or MCP, not the CLI:
[Runtime Ownership](../05-composition/10-runtime-ownership.md).

```text
auth, rate limit, validation ──▶ start services ──▶ open session ──▶ endpoint
(a cache or idempotency hit answers first and starts nothing)
```

`autostart_scope` sets who shares one start:

```python
    @POST(autostart="worker", autostart_scope="tenant")  # one start per tenant
    def render(self, prompt: str):
        return prompt
```

With no tenant on the request, `POST /api/models/render` answers `503`
`endpoint_autostart_identity_missing`.



| Situation | Behavior |
| --- | --- |
| Concurrent first calls in one scope | They share one start |
| Stream or WebSocket | Holds the service until close. A WebSocket starts it after the accepted handshake |
| `start()` raises | Stays `failed` for this runtime generation; no retry |
| Deadline passes in an `async def start()` | It is cancelled, `stop()` runs, a later request starts again. If `stop()` fails: `failed` |
| Deadline passes in a sync `start()` | It runs to the end; that request answers `503`, the service stays `ready` |
| More than 64 workspace activations | The least recently used idle one is stopped. All busy: `429` `endpoint_activation_limit` |
| Shutdown | Waits for starts in progress, then stops each started service once, in reverse order |
| Built-in `jobs`, `watchers` | Need job or watcher metadata on the endpoint |



`/_stackemic/health` and `/_stackemic/ready` list each activation as `dormant`, `starting`,
`ready`, `failed`, or `stopping`. A failure turns neither red.

## Keep state in a stream

`@STREAM` goes on `GET` or `POST`, above or below the HTTP decorator, without parentheses.
A method named `get` or `post` needs both too. A sync or async generator sets how it runs.

`Stream` keeps state across the yields of `count`:

```text
pass 1: Stream["total"] = 1  ──▶  data: {"total": 1}
pass 2: Stream["total"] = 2  ──▶  data: {"total": 2}
```

Each response starts empty and releases its state on completion, error, or cancellation.
Use `Stream[key]`, `get`, `setdefault`, `update`, `clear`, or `state`.

The language server reports a wrong verb or misplaced `Stream`.

## Read the errors



| You see | Why | Do this |
| --- | --- | --- |
| `503` `endpoint_autostart_unavailable` | No `ctx` service of that name, or no `start()` | Add it |
| `503` `endpoint_autostart_failed` | `start()` raised; `details.failure_type` names the error | Fix it, restart |
| `503` `endpoint_autostart_identity_missing` | A tenant, workspace, or principal scope has no identity | Authenticate, or widen the scope |
| `503` `endpoint_autostart_conflict` or `_scope_invalid` | The service object changed, or a hand-built route has an unknown scope | Keep one object; use a listed scope |
| `503` `request_timeout` | Slow start | Retry, or raise the deadline |
| WebSocket closed `1013` `Endpoint startup failed` | `start()` raised or passed the request timeout | Fix or speed up `start()` |
| `RuntimeError` from `Stream` | No active streaming response | Use it in a `@STREAM` handler |



A wrong option, such as `autostart=True`, raises `TypeError` or `ValueError` at import or
construction.

Next: [Streaming and WebSockets](../06-capabilities/09-streaming-and-websockets.md).
