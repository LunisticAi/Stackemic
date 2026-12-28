# Streaming and WebSockets

Use `@STREAM` to send results over HTTP while an endpoint produces them (SSE, server-sent events).
Use `@WEBSOCKET` to hold a connection that both sides can write to.

## Stream events and hold a connection

`join` puts each client in a room, stores each message, and sends it to the room. `watch`
streams the stored notes. The example needs `uv add 'stackemic[starlette]'` and `uv add --dev httpx`.

```python title="app.py"
from collections.abc import AsyncIterator

from pydantic import BaseModel as Schema
from stackemic import GET, STREAM, BaseModel, Session, Stack, Stackemic, Stream
from stackemic.databases import SQLite
from stackemic.schema import Integer, Mapped, String, mapped_column
from stackemic.websocket import WEBSOCKET, ConnectionManager, WebSocketConnection

rooms = ConnectionManager()

class Message(Schema):  # the wire type: a class body cannot name its own class
    text: str

class Note(Stack(BaseModel)):
    __tablename__ = "notes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    text: Mapped[str] = mapped_column(String(200))

    @STREAM
    @GET
    async def watch(self) -> AsyncIterator[dict]:
        for note in Session.query(Note).order_by(Note.id).all():
            Stream["sent"] = Stream.get("sent", 0) + 1  # kept across yields
            yield {"sent": Stream["sent"], "text": note.text}

    @WEBSOCKET("rooms/{room}", message_type=Message)
    async def join(self, websocket: WebSocketConnection, room: str):
        await websocket.accept()
        rooms.connect(websocket, room)
        try:
            await websocket.ready()
            async for message in websocket.iter_json():
                note = Note(text=Message.model_validate(message).text)
                Session.add(note)
                await Session.acommit()
                await rooms.broadcast(Message(text=note.text), room)
        finally:
            rooms.disconnect(websocket, room)

api = Stackemic(
    "notes",
    stacks=[Note],
    database=SQLite("notes.db"),
    prefix="/api",
    mode="dev",
    schema_management={"mode": "bootstrap"},
    policy_defaults={"auth": {"enabled": False, "required": False}},  # local demo only
)
app = api.app
```

`Message` is the type on the wire. It is a second class because the body of `Note` cannot name `Note`.

```python title="call.py"
from app import Note, api
from stackemic.tooling.testing.helpers import LifespanTestClient

with LifespanTestClient(api.app) as client:
    # Two people join a room. Each message is stored, then sent to both.
    with client.websocket_connect("/api/notes/rooms/lobby") as ann:
        with client.websocket_connect("/api/notes/rooms/lobby") as bob:
            ann.send_json({"text": "hi"})
            print("bob reads", bob.receive_json())
            print("ann reads", ann.receive_json())
            bob.send_json({"text": "hello"})
            print("ann reads", ann.receive_json())

    print(client.get("/api/notes/watch").text)  # the stored notes, as SSE

    print(list(api.stack(Note).watch()))  # in process: values, not SSE text
```

`python call.py` prints this after the startup report line:

```text
bob reads {'text': 'hi'}
ann reads {'text': 'hi'}
ann reads {'text': 'hello'}
data: {"sent": 1, "text": "hi"}

data: {"sent": 2, "text": "hello"}

[{'sent': 1, 'text': 'hi'}, {'sent': 2, 'text': 'hello'}]
```

To serve it, run `uv add websockets`, which `uvicorn` needs for WebSockets, then `uv run uvicorn app:app`.
Read the stream with `curl -N http://127.0.0.1:8000/api/notes/watch`.

## Declare a stream

| Rule of `@STREAM` (no parentheses) | If you break it |
| --- | --- |
| Goes with `@GET` or `@POST`, in either order, on a sync or async generator. | `TypeError`, such as `@STREAM requires GET or POST.` |
| No idempotency. | `ValueError: idempotency is not supported on stream endpoints` |
| Not a job, network task, or watch method. | `TypeError` |

`Stream`, imported from `stackemic`, keeps state across the yields of one response, as
`watch` does. Each response starts empty.

`Stream` works as a `dict` (`Stream[key]`, `in`, `get`, `setdefault`, `update`, `clear`, `state`).
Outside a streaming response it raises `RuntimeError: Stream requires an active streaming endpoint.`

## Call a stream route in process

Inside the application lifespan, await the call, then iterate:

```python title="stream.py"
import asyncio

from app import Note, api

async def main():
    async with api.app.router.lifespan_context(api.app):
        async for item in await api.astack(Note).watch():
            print(item)

asyncio.run(main())
```

```text
{'sent': 1, 'text': 'hi'}
{'sent': 2, 'text': 'hello'}
```

Name the caller of a protected route with `api.astack(Note, principal=...)`.
Outside the application lifespan, the call raises
`RuntimeError: Managed execution is unavailable outside the Stackemic ASGI lifespan.`

| Consumer | What it reads from the handler |
| --- | --- |
| `api.astack(Note)`, `api.stack(Note)`, merged child apps | The values, and the typed error |
| MCP tools | The values as a list, and a tool error |
| CLI commands | The values, and a `CliInvocationError` |
| Typed peer calls (`network.stack`) | The values, and `PeerCallError` |
| HTTP (Starlette, FastAPI) and the peer wire | SSE frames of the same values |

A refusal, a validation failure, or a setup timeout raises at the `await`. A later failure
raises the same typed error, or ends an HTTP stream with an `event: error` frame.

- The request deadline ends when the stream is ready, so a slow source is not cut.
- `break` closes the handler. The database session and the concurrency slot stay held until the stream ends.
- Items use the serializer of other responses. An item that cannot be serialized ends an HTTP stream with a redacted `internal_error` frame.

Browser streams: [Serve and sync client artifacts](11-client-artifacts.md).

## Write a WebSocket handler

A handler calls `accept()`, then reads and sends, as `join` does. `@WEBSOCKET` (alias
`@WS`) creates no HTTP route. Path values and query values arrive as typed arguments.



| `WEBSOCKET` argument | Default | Effect |
| --- | --- | --- |
| `path` | `""` | Path below the stack prefix. Takes `{name}` parameters. |
| `auth` | `None` | Access rule. See the next section. |
| `message_type` | `Any` | Type of the outgoing JSON. `send_json()` validates against it. |
| `policies` | `None` | Policy settings, merged over `{"events": {"enabled": True}}`. |
| `autostart` | `None` | Service names to start when the endpoint is admitted, after `accept()`. |
| `autostart_scope` | `"application"` | Scope of those services. |

| `WebSocketConnection` member | Use |
| --- | --- |
| `accept(subprotocol=None, headers=None)`, `close(code=1000, reason=None)` | Open, close. |
| `ready()` | Tell an SDK subscriber that it is registered. Once. |
| `send_text`, `send_json`, `send_bytes` | Send. |
| `receive_text`, `receive_json`, `receive_bytes` | Read one message. |
| `receive` | Read one raw ASGI message. A leave is a `websocket.disconnect` message. |
| `iter_text`, `iter_json`, `iter_bytes` | Loop until the client leaves. Other errors, such as invalid JSON, are raised. |
| `wait_for_disconnect()` | Drop input until the client leaves. Can run in its own task. |
| `client`, `path_params`, `query_params`, `headers`, `is_connected` | Connection data. |



When the client leaves, `accept`, `ready`, `send_*`, and `receive_*` raise
`stackemic.websocket.WebSocketDisconnect` with its `code` and `reason`, on every server and on
a peer stream. You do not have to catch it: put your cleanup in `finally`.

## Refuse a client with an error

Raise the same errors as in an HTTP endpoint. The client reads the reason in the close frame:

```python title="app.py" docs-check=imports extras=all
from stackemic import BaseModel, Stack
from stackemic.errors import NotFoundError
from stackemic.schema import Mapped, String, mapped_column
from stackemic.websocket import WEBSOCKET, WebSocketConnection

class Room(Stack(BaseModel)):
    __tablename__ = "rooms"
    name: Mapped[str] = mapped_column(String(80), nullable=False)

    @WEBSOCKET("{room_id}/chat", auth=False)
    async def chat(self, websocket: WebSocketConnection, room_id: int):
        await websocket.accept()
        room = await self.session.get(Room, room_id)
        if room is None:
            raise NotFoundError("This room does not exist")
        async for message in websocket.iter_json():
            await websocket.send_json({"room": room.name, "message": message})
```

```text
connect to room 99  ──▶ close 4404, reason "not_found"
```



| The handler ends with | The client gets | Service log |
| --- | --- | --- |
| `WebSocketDisconnect` | Nothing, it already left | Debug line only |
| An error with status 400 to 499 | `4000 + status`, and the error code as reason | Warning |
| Any other exception | `1011`, reason `Internal error` | Error with the traceback |



`error_mappings` and `error_mapper` apply too: [Error Mapping](../10-reference/08-error-mapping.md).

## Protect a WebSocket route

With the `Auth` plugin ([Auth](../07-plugins/02-auth.md)), a WebSocket route is closed by
default. To require a permission, use the mapping form:
`@WEBSOCKET("admin", auth={"permissions": ["admin"]})`.



| `auth=` | Anonymous | Signed in, no `admin` | Holds `admin` |
| --- | --- | --- | --- |
| `{"permissions": ["admin"]}` | `1008` | `1008` | Accepted |
| omitted, or `True` | `1008` | Accepted | Accepted |
| `False` | Accepted | Accepted | Accepted |



A string or a list, such as `auth="admin"`, checks sign-in only. A native client sends the `Authorization` header; a refusal before
`accept()` reaches it as HTTP `403`.

## Send to many connections

`ConnectionManager(queue_size=64, send_deadline=5.0)` takes values above 0. `get_manager()`
returns one manager for the whole process.

| Method | Effect |
| --- | --- |
| `connect(ws, group="default")`, `disconnect(ws, group=None)` | Join a group. Leave one, or all. |
| `await broadcast(message, group="default", exclude=None)` | Send JSON. Returns the number of queued sends. |
| `await broadcast_text(...)`, `await broadcast_bytes(...)` | The same for text and bytes. |
| `await send_personal(message, ws)` | Send JSON to one. `False` if it is not connected. |
| `get_connections(group)`, `count(group)`, `get_groups(ws)`, `groups()`, `total_count()` | Read membership. |
| `await close_group(group, code=1000, reason=None)` | Close one group. |
| `await close_all(code=1001, reason="Server shutting down")` | Close all. |

A full queue, a late send, or a failed send closes that connection with `1013`. A message that
does not fit `message_type` fails in each receiver, so `join` validates it before `broadcast`.

## Know when the database transaction ends

An open handler holds a pooled connection only while it uses the database:

| Point in the handler | Database transaction |
| --- | --- |
| `accept()` | A transaction scope opens. Its connection is taken at the first read or write. |
| Each `send_*` call and `ready()` | A read-only transaction commits, and its connection goes back to the pool. Loaded objects keep their state. |
| Each `receive_*` call and `iter_*` step | The scope commits and closes before the read. A new scope opens after it. |
| A send after uncommitted writes | The transaction stays open until the next receive or the end of the handler. |
| The handler ends | The scope commits, or rolls back when the handler fails. |

Commit writes before a long wait to send, or the handler keeps its connection.

## Subscribe from a browser

A generated WebSocket method returns a subscription. `message_type=Note` types and checks
each message. Set up the client as in
[JavaScript and TypeScript client](../04-basics/02-javascript-client.md), with project key `notes`, then:

```ts
// In a frontend component, for the `join` route of app.py
import { NoteStack } from "stackemic";

const subscription = NoteStack.join({ room: "lobby" }, {
  onMessage: (note) => console.log(note.text), // string
  onReady: ({ reconnected }) => console.log(reconnected),
  onStateChange: (state) => console.log(state),
  onError: (error) => console.error(error.code),
});

subscription.dispose(); // on component cleanup
```

The browser only receives.

- Call `ready()` after you register the connection. `onReady` then runs once per connection.
- State `open` means the handshake is done, not that the subscription is ready.
- Messages can arrive before `onReady`. A reconnect replays nothing, so read current state at each `onReady`.
- Without `message_type`, the TypeScript type is `unknown`.
- The browser checks types, fields, and enums, not `format`. Stackemic timestamps are naive UTC: declare `AwareDatetime` to send an offset.

### Subscription options

| Option of a subscription | Default | Effect |
| --- | --- | --- |
| `onMessage`, `onReady`, `onStateChange`, `onError` | none | Callbacks. |
| `signal` | none | Cancels the subscription. |
| `timeoutMs` | `10000` | Deadline up to readiness. |
| `reconnect` | 5 attempts per interruption, 250 to 10000 ms | `false`, or `{ attempts, delayMs, maxDelayMs }`. Delays double, with jitter. |

The client option `websocket` sets `timeoutMs` and `reconnect` for all subscriptions. It also
takes `getToken` (bearer token, also async, at each attempt) and `createSocket(url, protocols)`.

`state` is `connecting`, `open`, `reconnecting`, `closed`, or `failed`. `dispose()` stops timers,
closes the socket, and suppresses late callbacks.

### Authenticate the browser

The subscription sends the bearer token of `createStackemic({ defaultHeaders: { Authorization } })`.
It opens `stackemic.json.v1` and sends the token in the first frame, never in the URL. The server
waits 5 seconds for it, then runs the permission checks. HTTP interceptors do not run. Use HTTPS/WSS.

### Handle subscription errors

`onError` receives a `StackemicWebSocketError` with `code`, `closeCode`, `closeReason`, and
`pointer`. After a refusal, `closeCode` is for example `4404` and `closeReason` is `not_found`.

| `code` | Why | Retried |
| --- | --- | --- |
| `connection` | Closed, or failed to open. | On close codes `1001`, `1006`, `1011`, `1012`, `1013`, and on a failed open. |
| `timeout` | No `ready` within `timeoutMs`. | Yes |
| `message` | Invalid frame, or a value that fails the schema. `pointer` names it, such as `/created_at`. | No |
| `protocol` | The server did not negotiate `stackemic.json.v1`. | No |
| `authentication` | `getToken` threw or returned an invalid token. | No |
| `callback` | Your callback threw. The subscription continues. | |

Close code `1000` and codes `4000` to `4999` do not retry. A server handler that wants a retry
closes with `1011`. A `defaultHeaders` entry other than one bearer `Authorization` throws
`Browser WebSocket cannot send custom HTTP headers; only bearer Authorization is supported`.

## Live feed

Watch tables, nodes, or jobs without polling. An endpoint sends the feed with `self.live.stream(websocket, topics)`.

```mermaid
flowchart LR
    E["Endpoint in the main process"] --> B["Live bus of the server"]
    W["Endpoint in a pool worker"] --> B
    C["Installed CLI command"] --> B
    J["Jobs, node network"] --> B
    B --> S["Browsers that watch the topic"]
```

Add to `app.py`, and pass `stacks=[Note, Project]`:

```python
from sqlalchemy import update
from stackemic import POST
from stackemic.live import LiveMessage

class Project(Stack(BaseModel)):
    __tablename__ = "projects"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    revision: Mapped[int] = mapped_column(Integer, default=0)

    @POST
    def add(self):
        Session.add(Project(id=1))

    @POST("{project_id}/bump")
    def bump(self, project_id: int):
        bumped = update(Project).where(Project.id == project_id)
        Session.execute(bumped.values(revision=Project.revision + 1))  # not an ORM flush
        self.live.note_change(Project, project_id)

    @WEBSOCKET("live", message_type=LiveMessage)
    async def feed(self, websocket: WebSocketConnection, topics: list[str]):
        await self.live.stream(websocket, topics)
```

```python title="feed.py"
import json

from app import api
from stackemic.tooling.testing.helpers import LifespanTestClient

topics = json.dumps(["tables.projects", "news"])

with LifespanTestClient(api.app) as client:
    with client.websocket_connect(f"/api/projects/live?topics={topics}") as feed:

        def show():
            event = feed.receive_json()
            what = event["data"].get("operation") or event["data"]
            print(event["kind"], event["topic"], event["key"], what)

        show()
        show()
        client.post("/api/projects/add")
        show()
        client.post("/api/projects/1/bump")
        show()
        api.live.publish("news", key="1", data={"title": "Hello"})
        show()
```

```text
reset tables.projects None {}
reset news None {}
event tables.projects 1 insert
event tables.projects 1 update
event news 1 {'title': 'Hello'}
```

Each `LiveMessage` has `topic`, `kind` (`event` or `reset`), `key`, and `data`.



| Topic | Key | Data |
| --- | --- | --- |
| `tables.<table name>` | Row ID | `operation`, `origin` (`local` or `remote`), `node_id` |
| `network.nodes` | Node ID | `state`, `version`, `application_version`, `release`; the own node adds `network_state`, `reason` |
| `network.replication` | Node ID | `kind`, `application_version`, `replication_digest`, `table`, `reason` |
| `jobs` | Job ID (from `enqueue`) | `state`, `operation`; a routed job publishes on its origin |
| Any other name | Free | Free JSON, from `self.live.publish(topic, key=..., data=...)` |

| Behaviour | Rule |
| --- | --- |
| Topics (the client sends a JSON list) | 1 to 64 distinct names of at most 200 characters. Otherwise `ValueError`, and close code `1011`. |
| `reset` | One per topic at connect. Read the current state, then apply the events. |
| Slow subscriber | More than 1024 events behind gets a new `reset` for each topic. |
| Access | No check per topic. Check `topics` before `stream`: give users only what they can read. |
| Scope | One bus for each server, in its main process. A pool worker and an installed CLI command send their messages and committed changes to it. Two servers do not share a bus. No replay after a disconnect. |
| Timing | `publish` is thread safe. Table and job events come after the commit, also for replicated rows. |



### Announce a change that the ORM does not see

`tables.*` events come from ORM flushes. A Core statement, such as the `update` in `bump`, sends
none, so call `self.live.note_change(table, key, operation="update")` for each row.

| Argument | Value |
| --- | --- |
| `table` | A mapped class, a `Table`, or a table name. |
| `key` | The row ID. |
| `operation` | `insert`, `update` (default), or `delete`. |

The commit sends the event and runs the change hooks; a rollback drops it. Call it where a
`Session` is bound, such as an endpoint or a job `checkpoint()`. Otherwise it raises `RuntimeError`.

`LiveBus` (`stackemic.live`) is the only publisher object. `ChangeDispatcher` publishes `tables.*` and runs
change hooks. `note_job_change` (`runtime/jobs/store.py`) notes job states in `session.info` for the
`after_commit` publisher. `LiveBus.note_change` calls `core.contracts.changes.note_change` on the bound session, so
explicit and ORM notes share `PENDING_CHANGES`. `WebSocketConnection.wait_for_disconnect` skips the message
scope hooks.

## Streams in a worker pool

A stream of a pooled endpoint keeps its worker until the stream ends. A WebSocket always runs in the
main process:



| Endpoint | Process | What it occupies |
| --- | --- | --- |
| Stream in a pool | Worker | One worker, until the stream ends |
| Stream without a pool | Main process | No worker |
| WebSocket, live feed subscription | Main process | No worker |



The worker sends the next item only after the main process took the previous one, so a slow client
does not fill the memory. When the client leaves, the stream stops and the worker is free again. Give
long streams their own pool, see [Worker pools](23-worker-pools.md).

## Cleanup on cancellation and failure

| You see | Why | Do this |
| --- | --- | --- |
| A handler runs after its client leaves | It waits on a queue or a process, not on the socket. | Run `wait_for_disconnect()` meanwhile. |
| Close code `1008` | Policy denied, invalid arguments, or bad authentication frame. | Check `auth`, path, and query. |
| Close code `4400` to `4499` | The handler raised a client error. | Read the reason of the close frame. |
| Close code `1011` | The handler raised another error. | Read the service log. |
| Close code `1013` | Slow consumer, failed send, runtime not ready, or failed `autostart`. | Reconnect. |
| A cancelled connection in the service log | A stop waits `shutdown_timeout_seconds`, then cancels. | Re-raise `asyncio.CancelledError` after cleanup. |

Do not catch `BaseException`. The service log: [Runtime Tools and DevTools](../09-operate/09-runtime-tools.md).

## Related guides

- [Route Resilience](08-route-resilience.md): timeouts and concurrency.
- [Transport context and endpoint errors](../04-basics/05-transport-context-and-errors.md): mapped transport errors.
- [Node Network](15-node-network.md): SSE and WebSocket routes from other nodes.
