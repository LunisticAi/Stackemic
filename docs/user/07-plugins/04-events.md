# Events

## Purpose and ownership

Tell other parts of your application that something happened, such as a published document.
Your endpoint emits a named event, and each subscribed function receives the payload.

```text
                          ┌─▶ handler, priority 10 ─┐
self.events.emit(name) ───┤                         ├─▶ list of results
                          └─▶ handler, priority 0  ─┘
```

Events stay inside one server. They are not a queue, a broadcast between servers, or a message broker.

## Install

```bash
uv add 'stackemic[starlette]'  # includes stackemic-events
uv add --dev httpx             # for the in-process test client on this page
```

## Configure

Save this application as `app.py`. One endpoint emits, two functions subscribe:

```python title="app.py"
from stackemic import POST, BaseModel, Stack, Stackemic
from stackemic.databases import SQLite
from stackemic.plugins.events import Events

class Publishing(Stack(BaseModel)):
    @POST("publish")
    async def publish(self, title: str):
        results = await self.events.emit("document.published", {"title": title})
        return {"notifications": results}

api = Stackemic(
    "publishing-events",
    stacks=[Publishing],
    database=SQLite(":memory:"),
    plugins=[Events()],
    policy_defaults={"auth": {"enabled": False, "required": False}},  # demo only: public routes
)
app = api.app

@api.events.on("document.published")
def index_document(payload):
    return f"indexed {payload['title']}"

@api.events.on("document.published", priority=10)  # higher runs first
async def notify_author(payload):
    return "author notified"
```

`Events()` has no options, and you can leave it out: `api.events` and `self.events` exist on every
application. The demonstration turns authentication off.

## Verify

Save `verify.py` beside `app.py`, then run `uv run python verify.py`:

```python title="verify.py"
from app import api
from stackemic.tooling.testing.helpers import LifespanTestClient

with LifespanTestClient(api.app) as client:
    response = client.post("/publishing/publish", json={"title": "Notes"})
    print(response.status_code, response.json())
assert response.json() == {"notifications": ["author notified", "indexed Notes"]}
print("priority order verified")
```

```text
201 {'notifications': ['author notified', 'indexed Notes']}
priority order verified
```

Handlers run one after the other, the highest priority first. A handler is a normal or an `async`
function. `emit` returns their results in that order.

You can also emit outside a request. In `async` code, `await` the call:

```python
from app import api

print(api.events.emit("document.published", {"title": "Memo"}))
```

```text
['author notified', 'indexed Memo']
```

## Let Stackemic name the event

Inside an endpoint, `emit(payload)` builds the name `<application>.<class>.<method>` in snake
case. Add to `Publishing`, then add the subscriber to `app.py`:

```python
    @POST("archive")
    def archive(self, title: str):
        return {"notifications": self.events.emit({"title": title})}
```

```python
@api.events.on("publishing_events.publishing.archive")
def log_archive(payload):
    return f"archived {payload['title']}"
```

## Stop a handler

Call the endpoint, remove the subscriber, call it again:

```python
from app import api, log_archive
from stackemic.tooling.testing.helpers import LifespanTestClient

with LifespanTestClient(api.app) as client:
    print(client.post("/publishing/archive", json={"title": "Notes"}).json())
    api.events.unsubscribe("publishing_events.publishing.archive", log_archive)
    print(client.post("/publishing/archive", json={"title": "Notes"}).json())
```

```text
{'notifications': ['archived Notes']}
{'notifications': []}
```

## Emit from a worker pool

An endpoint in a worker pool can emit events. Where a handler runs depends on when you added it:

```mermaid
flowchart LR
    E["self.events.emit in a worker"] --> A["Handlers from app.py: run in the worker"]
    E --> B["Handlers added after the start: run in the main process"]
    A --> R["Results in priority order"]
    B --> R
```

A handler from `app.py` runs in the process that emits, inside the call, as it does without a
pool. If it changes a module variable, it changes the copy of that process only. A server that you
start with `stackemic run --processes N` does not receive the events of the other servers. See
[Worker pools](../06-capabilities/23-worker-pools.md).

## Observe the requests of your routes

`events_policy` is a different tool: one function that watches requests, not named events. In
`app.py`, define it above `api` and pass `events_policy=trace` to `Stackemic`:

```python
def trace(stage, route_spec, payload):
    print(stage, route_spec.method_name, payload)
```

`verify.py` then also prints:

```text
pre publish {'title': 'Notes'}
post publish {'notifications': ['author notified', 'indexed Notes']}
```



| Argument | Content |
| --- | --- |
| `stage` | `"pre"` before the endpoint, `"post"` after it, `"error"` when the request fails |
| `route_spec` | The route: `method_name`, `path`, `http_method` |
| `payload` | The request arguments, the result, or the exception |



The function can be `async`. It runs for every route. `events=False` on a route turns it off there. It does not change
`self.events.emit`. Policy order:
[Policies](../06-capabilities/06-request-policies.md).

## Event methods



| Call | Effect |
| --- | --- |
| `api.events.on(name, priority=0)` | Decorator that subscribes a function |
| `api.events.subscribe(name, handler, priority=0)` | The same, without decorator |
| `api.events.unsubscribe(name, handler)` | Removes this function from the event |
| `api.events.listeners(name)` | The subscribed functions, in run order |
| `api.events.has_handlers(name)` | `True` if one function or more is subscribed |
| `self.events.emit(name, payload)` | Runs the handlers. `await` it in an `async` function |
| `self.events.emit(payload)` | The same, with the inferred name |
| `await self.events.emit_async(name, payload)` | The explicit `async` form |
| `self.events.emit_now(name, payload)` | The explicit synchronous form |



`priority` is an integer. `api.events` has the same emit methods as `self.events`. Outside a request,
give the name.

## Limits and failure behavior



| You see | Why | Do this |
| --- | --- | --- |
| A result is `None`, and the log says `Event handler 'bad' failed for '...'` | The handler raised. The others still run, and the request succeeds | Check the results, or handle errors in the handler |
| No handler runs after `emit("name")` | One argument is the payload, not the name | Pass a payload: `emit("name", None)` |
| `RuntimeError`: `Cannot infer event name outside an endpoint context.` | `emit(payload)` outside a request | Give the name |
| `RuntimeError`: `emit_now() cannot be used from async functions` | Synchronous form in `async` code | `await self.events.emit(...)` |
| `ValueError`: `event_name must be a non-empty string.` | Empty name in a subscription | Give a name |
| `unsubscribe` keeps a method such as `obj.send` | It compares the function object itself | Keep the object that you subscribed, and pass it |
| `500`, log `Events policy listener failed` | `events_policy` raised in `pre` or `post`. The code is `events_policy_failed` with `mode="dev"`, else `internal_error` | Catch errors in the function |
| Only a log line | `events_policy` raised in `error` | Read the log |



**An event is sent when you call `emit`, not when the transaction commits.** A later rollback
does not undo what a handler did. A slow handler delays the response, and in `async` code a
blocking handler also blocks the event loop. There is no storage, replay,
retry or delivery between servers.

Next: [Durable Jobs](../06-capabilities/05-durable-jobs.md) for work that must survive a restart. If
a message must leave only after a commit, write it to a table (an outbox) and send it from a job.
