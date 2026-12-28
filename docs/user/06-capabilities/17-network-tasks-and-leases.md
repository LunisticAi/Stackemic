# Network tasks and leases

A network task is an endless loop that Stackemic keeps running, on each node or once in the network.
Use it for work that needs one worker, such as the only reader of a queue. It runs under a lease: a
named claim with one holder and a time limit.

## Run one consumer of a queue

```python title="app.py"
import asyncio

from stackemic import GET, BaseModel, Session, Stack, Stackemic, network
from stackemic.databases import SQLite

INBOX = ["monday", "tuesday"]  # stands for an external queue with one reader

class Report(Stack(BaseModel)):
    __tablename__ = "reports"

    title: str = ""

    @network(ttl_seconds=30)  # Stackemic starts this and keeps it running
    async def consume(self) -> None:
        while not self.lease.lost.is_set():  # set when the task must stop
            if not INBOX:
                await asyncio.sleep(0.1)
                continue
            async with self.lease.transaction():  # commits only with the lease
                Session.add(Report(title=INBOX[0]))
            INBOX.pop(0)

    @GET
    def titles(self):
        return [report.title for report in Session.query(Report)]

api = Stackemic(
    "newsroom",
    stacks=[Report],
    database=SQLite("newsroom.db"),
    mode="dev",
    schema_management={"mode": "bootstrap"},
    policy_defaults={"auth": {"enabled": False, "required": False}},  # local demo only
)
app = api.app
```

```python title="call.py"
import time

from app import api, app
from stackemic.tooling.testing.helpers import LifespanTestClient

with LifespanTestClient(app) as client:
    time.sleep(0.5)  # let the task read the inbox
    print(client.get("/reports/titles").json())
    for lease in api.leases.list("network."):
        print(lease.name, lease.holder, lease.token)
```

`python call.py` prints these lines after the startup log:

```text
['monday', 'tuesday']
network.report.consume local 1
```

Without a node network the lease is local, so its holder is `local`. `1` is the token: the number of
times the lease was taken.

## Choose a network task, a job, or a lease

| You have | Use |
| --- | --- |
| Work that ends, with retries and a result, also on a schedule | `@job` ([Durable Jobs](05-durable-jobs.md)) |
| A loop with no end and no payload | `@network` |
| A block of code that must not run twice at once | [`self.leases`](#hold-a-lease-in-your-code) |

## Declare a network task

`@network` marks an `async` method whose only parameter is `self`. Use `Session` inside
`self.lease.transaction()`.
A direct call, or `self.lease` in another method, raises `RuntimeError`.

It cannot also be an HTTP endpoint, a `@watch` method, or a `@job`, or be named `get`, `post`, `put`,
`patch`, or `delete`: each raises `TypeError`.

| Argument | Default | Effect |
| --- | --- | --- |
| `name` | Class name in lowercase, `.`, method name | The lease is `network.<name>`. Matches `^[a-z0-9][a-z0-9._-]{0,62}$`, unique in the application |
| `permission` | `None` (every node) | Only a node with this permission runs the task. Declare it in `Stackemic(access=...)` |
| `scope` | `None` (see below) | `"local"` or `"network"` |
| `ttl_seconds` | `30.0` | How long the lease lasts without a renewal. At least `1.0` |

A task that returns or raises does not end for good:

```text
get lease ──▶ run the method ──▶ returns, raises, or loses the lease
    ▲                                        │
    └───── wait ttl_seconds / 3 ◀── release ─┘
```

- An exception is logged as `network task <name> failed` in `stackemic.network_tasks`.
- To stop a task, Stackemic sets `self.lease.lost`. Return then.
- `self.lease.transaction()` checks the lease when it opens and before the commit. A lost lease raises
  `LeaseLost` and rolls back the rows you added and the jobs you staged with `self.jobs.enqueue(...)`.
- A node that has `network=` but has not joined starts no network task.

A node checks `permission` each time it tries to take the lease. A running task stops when the admin node
refuses to renew a reserved lease (see below); a task with a local scope runs until the application stops.

## Run it on each node, or once in the network

| Scope | Runs | Lease held in |
| --- | --- | --- |
| `"local"` | In each process | Memory of the process |
| `"network"` | On one node of the network | Admin node; needs [Node Network](15-node-network.md) |

The first line that gives a value decides the scope:

| Order | Source | Example |
| --- | --- | --- |
| 1 | Override of the deployment | `Network(scopes={Report.consume: "local"})` |
| 2 | Declaration | `@network(scope="network")` |
| 3 | Mode of the network | `Network(scope="network")`; the default is `"local"` |
| 4 | No network | `"local"`, whatever the declaration says |

## Hold a lease in your code

Add to `Report` (and import `POST`):

```python
    @POST
    async def export(self):
        async with self.leases.hold("exports.nightly", ttl_seconds=60) as lease:
            busy = await self.leases.acquire("exports.nightly")  # None: already held
            view = self.leases.get("exports.nightly")
            lease.check()  # raises LeaseLost before an effect you cannot undo
            return {"token": lease.token, "second": busy, "holder": view.holder}
```

In `call.py`, call it twice:

```python
    print(client.post("/reports/export").json())
    print(client.post("/reports/export").json())
    view = api.leases.get("exports.nightly")
    print(view.token, view.holder)
```

```text
{'token': 1, 'second': None, 'holder': 'local'}
{'token': 2, 'second': None, 'holder': 'local'}
2 None
```

| Call | Result |
| --- | --- |
| `async with hold(name)` | Waits for the lease, renews it, and releases it at the end of the block |
| `await acquire(name)` | A `Lease`, or `None` while it is held. You renew and release it |
| `await renew(lease)`, `await release(lease)` | Extends the lease, or frees it at once |
| `get(name)` | A `LeaseView`, or `None` for a name that was never taken. Not `async` |
| `list(prefix="")` | A tuple of `LeaseView`, free leases included. Not `async` |

| Keyword | Calls | Default | Values |
| --- | --- | --- | --- |
| `ttl_seconds` | `hold`, `acquire` | `30.0` | At least `1.0` |
| `metadata` | `hold`, `acquire` | `{}` | A JSON object, at most 4096 bytes |
| `network` | `hold`, `acquire`, `get`, `list` | `None` (the network mode) | `"local"`, or `"network"` with a node network |

A `LeaseView` has `name`, `token`, `holder` (node ID, `None` when free), `ttl_seconds`, `acquired_at`
(Unix time, `None` when free), and `metadata`. With a network, each node reads its copy of the lease
table, which can lag the admin node.

A lease name matches `^[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}$`.

## Stop a node that lost its lease from writing

| On a `Lease` | Effect |
| --- | --- |
| `lease.valid()` | `True` while the lease is not lost and its deadline has not passed |
| `lease.check()` | Raises `LeaseLost` when the lease is not valid |
| `lease.lost` | An `asyncio.Event`, set when the lease is lost or released |
| `lease.transaction()` | A write transaction that checks the lease. Only in a `@network` method |
| `lease.token` | The fencing token: it goes up each time the lease is taken |

It also has `name`, `holder`, `ttl_seconds`, `metadata`, and `scope`. Send `lease.token` with each
write to an external system, and let that system refuse a lower token than it has seen. Network tokens
survive a restart of the admin node; local tokens restart with the process.

## Know when another node takes over

The holder renews every `ttl_seconds / 3`. Its deadline always ends before the admin node's:

```text
holder   send renewal ──── ttl_seconds ────▶ stops
admin       receives it ──── ttl_seconds ────▶ deadline ── grace ──▶ free
other node                                                           takes it
```

| Event | What happens |
| --- | --- |
| The holder releases it, or its task stops | Free at once |
| The holder dies or freezes | Free after the admin deadline plus `Network(lease_grace_seconds=2.0)` |
| The admin node restarts | A held lease stays held for one full `ttl_seconds` from the start |
| A node cannot reach the admin node | It takes and renews no network lease; a holder stops at its deadline |

A stopped network task has `shutdown_timeout_seconds` (default `5.0`) to return, but never past the
deadline of its lease. Then it is cancelled.

In a split network, network-scoped tasks and network schedules
([Durable Jobs](05-durable-jobs.md)) run only on the side of the admin node.
Requests are still served.

## Reserve lease names for a permission

On the admin node, `lease_permissions` maps a lease name prefix to permissions. A node needs one of them,
in its certificate, to hold such a name.

```python
Network(transport=transport, roles=("admin",), lease_permissions={"exports.": ("exports.run",)})
```

| Lease name | What decides | A node can hold it with |
| --- | --- | --- |
| `exports.nightly` | The prefix `"exports."` | `exports.run` |
| `network.report.consume`, `permission="reports.run"` | The network task | `reports.run` |
| `cleanup` | Nothing | Any permission |

- The permission of a network task with a network scope wins over a prefix, if the admin node mounts the task.
- Of two matching prefixes, the longer one wins.
- Only the admin node configuration counts.

A holder whose certificate loses the permission cannot renew: its next renewal raises `LeaseLost`. A
tenant node cannot hold any lease.

## Lease names of folder watchers

`Folder(scope="network")` in `@watch` takes the lease `watch.<hash>`. Do not use the prefix `watch.`
for your own leases. See
[Route Watcher](14-route-watcher.md).

## Add a network task from a plugin

A plugin contributes `NetworkTask(name, run, permission=None, scope=None, ttl_seconds=30.0)`. `run` gets
the `Lease`, which has no `transaction()`, and `Network(scopes=...)` does not override its scope.

```python
from stackemic import Lease
from stackemic.plugins.sdk import NetworkTask, PluginContribution

async def beat(lease: Lease) -> None:
    print("running under", lease.name)
    await lease.lost.wait()  # return when the lease is lost

class Heartbeat:
    name = "heartbeat"

    def build(self, ctx):
        return PluginContribution(network_tasks=(NetworkTask("heartbeat", beat),))
```

With `Stackemic(..., stacks=[Report], plugins=[Heartbeat()])`, the start prints:

```text
running under network.heartbeat
```

## Inspect and release leases

```bash
stackemic network leases --app app:api --prefix network.
stackemic network release-lease --app app:api network.report.consume   # admin node only
```

Both need a node network and print JSON.

`release-lease` raises the token. The old holder learns it at its next renewal. Until then it can
still write, also in `lease.transaction()`, while another node holds the lease. See [Operate a Node Network](../09-operate/10-node-network.md).

## Fix a problem

`Lease`, `LeaseView`, and the errors below come from `stackemic`; their base `LeaseError` from
`stackemic.runtime.leases`.

| You see | Why | Do this |
| --- | --- | --- |
| `LeaseLost` (`lease_lost`) | The deadline passed, or another holder took the lease | Stop the work |
| `LeaseUnavailable` (`lease_unavailable`) | The admin node cannot be reached | Try later. `hold` waits by itself |
| `LeaseRefused` (`lease_refused`), a `PermissionError` | The node lacks the permission, or is a tenant node | Change the configuration; a retry gives the same answer |
| `network task <name> cannot take its lease` | The same refusal for a task; logged once, retried | Give the node the permission |
| `Lease.transaction() is available in a @network Stack method` | A lease from `hold`, `acquire`, or a plugin task | Use `lease.check()` before the write |
| `Network task network.<name> needs permission 'x', ...` at start | `Stackemic(access=...)` does not declare it | Declare it |

The logger `stackemic.leases` records `lease acquired`, `lease lost`, `lease released`,
`lease release failed: authority unavailable`, and `lease authority unavailable` (once for each change
of state).
