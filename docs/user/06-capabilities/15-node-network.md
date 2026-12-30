# Node Network

A node network connects several Stackemic applications as peers over the public
internet. Use it to call endpoints, share tables and files, and run jobs on other
machines, with end-to-end encrypted connections.

```text
admin node ── signs a certificate for each invited node
   │
   │   nodes connect directly, or through a relay (a server that you run)
   ├──────────▶ node (worker) ◀──┐
   └──────────▶ node (worker) ◀──┘  calls, streams, rows, files, jobs,
                                    forwarded services
```

## Install

```bash
uv add 'stackemic[starlette]' 'stackemic-core[network]' stackemic-iroh
```

`stackemic-core[network]` adds `cryptography`. A transport package supplies the
connections: see [iroh](../08-adapters/08-iroh.md). A node needs a
file-backed SQLite database.

## Run two nodes

One application file runs on both nodes. The `FLEET_NODE` variable picks the database,
the keys, and the role.

```python title="app.py"
import os

from stackemic import GET, POST, BaseModel, Network, Session, Stack, Stackemic
from stackemic.access import Access
from stackemic.adapters.iroh import Iroh
from stackemic.databases import SQLite

NODE = os.environ.get("FLEET_NODE", "admin")  # "admin" or "worker": one database each

class Readings(Stack(BaseModel)):
    __tablename__ = "readings"
    __route__ = "readings"
    __network__ = "multi_writer"  # every data node gets every row

    machine: str
    celsius: float

    @GET("count", permissions=["admin"])  # other nodes may call it: see expose=
    def count(self):
        return {"machine": NODE, "rows": Session.query(Readings).count()}

    @POST(auth=False)  # auth=False: local demo only
    def add(self, celsius: float):
        Session.add(Readings(machine=NODE, celsius=celsius))
        Session.commit()
        return {"saved_on": NODE}

    @GET(auth=False)
    def all(self):
        return [[r.machine, r.celsius] for r in Session.query(Readings).all()]

    @GET(auth=False)
    def nodes(self):
        return [[n.permissions[0], n.state] for n in self.network.nodes()]

    @GET(auth=False)
    async def ask(self, node_id: str):
        return await self.network.call(node_id, Readings.count)

api = Stackemic(
    "fleet",
    stacks=[Readings],
    database=SQLite(f"{NODE}.db"),
    mode="dev",
    access=Access(permissions=("runner",)),
    network=Network(
        # A local test relay. In production: two https:// relay URLs.
        transport=Iroh(relays=("http://127.0.0.1:3340",), allow_insecure_relays=True),
        roles=("admin",) if NODE == "admin" else ("runner",),
        data_permissions=("admin", "runner"),
        expose=(Readings.count,),
        key_dir=f"{NODE}-keys",
    ),
)
```

Start a local relay with `iroh-relay --dev` ([iroh](../08-adapters/08-iroh.md) installs it).
Then create the network on the admin node, and invite and join the worker. A ticket is a
one-time invite string.

```bash
FLEET_NODE=admin  stackemic network init   --app app:api
FLEET_NODE=admin  stackemic run app:api --port 8701                       # terminal 1
FLEET_NODE=admin  stackemic network invite --app app:api --roles runner   # prints a ticket
FLEET_NODE=worker stackemic network join   --app app:api <ticket>
FLEET_NODE=worker stackemic run app:api --port 8702                       # terminal 2
```

Then write on the worker and read on the admin node. `<worker-id>` is the `node` value that
`join` prints.

```bash
curl localhost:8701/readings/nodes
curl localhost:8702/readings/add -H 'content-type: application/json' -d '{"celsius": 21.5}'
curl localhost:8701/readings/all                      # the row has replicated
curl "localhost:8701/readings/ask?node_id=<worker-id>"   # runs on the worker
```

```json
[["admin","self"],["runner","connected"]]
{"saved_on":"worker"}
[["worker",21.5]]
{"machine":"worker","rows":1}
```

A certificate names the application that it admits (`invite --application NAME` sets it). A
join, hello, or member record for another application is refused. A tenant invite (`--tenant`)
binds the node to that tenant. To change the roles of a member, remove a node, or repair a
membership, see [Operate a Node Network](../09-operate/10-node-network.md).

The admin node keeps the grant of each member: the names that its invite gave. To change it,
`--roles` replaces the grant, and `--add` and `--remove` change single names. The grant can name a
role or permission that a later version of the application does not declare. The member then renews
without it. It gets the name back when the application declares it again. See
[Operate a Node Network](../09-operate/10-node-network.md), sections "Renew and revoke" and "Change the roles of
a member".

## Configure a node

`Network(...)` on `Stackemic(...)` holds all settings. Stacks, models, and endpoint
decorators stay as they are.

```python
from stackemic import JobsConfig, Network, Service

network = Network(
    transport=transport,  # for example Iroh(relays=(...))
    roles=("runner",),
    queues=("runner",),  # needs jobs=JobsConfig()
    job_permissions=("client",),
    claim_permissions=("runner",),
    data_permissions=("admin", "runner"),
    services={"code-server": Service(target="127.0.0.1:8080", permissions=("client",))},
    labels=("gpu", "linux"),
    advertised_keys=("slots_free",),
)
```



| Field | Default | Meaning |
|---|---|---|
| `transport` | required | A peer transport such as `Iroh(...)`. |
| `roles` | required | Role or permission names that this node gets. |
| `queues` | `()` | Job queues that this node pulls. |
| `job_permissions` | `()` | Permissions of the origins whose jobs this node runs and cancels. Required with `queues`. |
| `claim_permissions` | `()` | Permissions of the nodes that may claim jobs. Required with `queues`; `roles` must give one. |
| `data_permissions` | `("admin",)` | Permissions that read and write replicated data. |
| `expose` | `()` | Endpoint methods that other nodes may call. |
| `lease_permissions` | `{}` | Lease name prefix to permissions; the admin node's value counts. See [Network tasks and leases](17-network-tasks-and-leases.md). |
| `scope` | `"local"` | Scope of items that declare none: `"local"` or `"network"`. |
| `scopes` | `{}` | Scope overrides by model class or `@job` operation. |
| `live` | `()` | Models that converge first. |
| `admin_written` | `()` | Replicated models that only the admin writes. |
| `services` | `{}` | Name to `Service(target, permissions, tenants)`. |
| `labels` | `()` | At most 32 runner labels, each `^[a-z0-9][a-z0-9._-]{0,62}$`. Peers see them. |
| `advertised_keys` | `()` | Names of advertised values; at most 64 characters each. |
| `capacity` | `None` | A `NodeCapacity`: the part of this machine that jobs may use. See [Capacity and routing](#capacity-and-routing). |
| `routing` | `None` | The routing strategy of this runner; with `capacity`, the default is `most_room`. Needs `capacity`. |
| `advertise` | `{}` | Name to function: the node advertises the current value of each function. See [Advertise values](#advertise-values). |
| `admission` | `None` | A `JobAdmission` that admits routed job offers. Needs `queues`. |
| `key_dir` | `<database file>.network/` | Private directory for keys and the certificate. |
| `blob_dir` | `<database file>.blobs/` | Blob directory. |
| `max_blob_bytes` | 1 GiB | Largest blob, 1 byte to 1 TiB. |
| `blob_store_max_bytes` | `None` | Above this size, old unpinned blobs are deleted. `None`: never. |
| `blob_gc_interval_seconds` | `600.0` | Wait between blob collection rounds. |
| `blob_fetch_peers` | `4` | Peers that one fetch reads at once, 1-16. |
| `stream_idle_timeout_seconds` | `None` | Reset a channel that waits longer for a frame. `None`: never. |
| `light_stream_budget` | `64` | Open route streams of one light session, 1-96. See [Stream budget](#stream-budget). |
| `heartbeat_interval_seconds` | `2.0` | Heartbeat period. |
| `suspect_after_missed_heartbeats` | `3` | Missed beats before `suspect`, at least 1. |
| `dead_after_seconds` | `30.0` | Silence before `dead`. Exceeds interval times missed beats. |
| `view_size` | `8` | Peers with a session, 2-32. |
| `idle_session_seconds` | `60.0` | Unused call sessions close. Exceeds `rpc_timeout_seconds`. |
| `claim_lease_seconds` | `60.0` | Life of an unrenewed job claim; at least 3 heartbeats. |
| `sync_interval_seconds` | `10.0` | Period of the replication repair round. |
| `sync_batch_size` | `500` | Changes per batch, 1-10000. |
| `max_message_bytes` | 4 MiB | Largest peer message, 65536-67108864. Use one value on every node. |
| `max_clock_drift_seconds` | `300.0` | Largest accepted clock skew. |
| `change_retention_seconds` | 7 days | How long a superseded change stays in the log. |
| `invite_ttl_seconds` | `900.0` | Default invite lifetime. |
| `certificate_ttl_seconds` | 30 days | Certificate lifetime. |
| `role_certificate_ttl_seconds` | `{}` | Lifetime by permission name. Each exceeds `renew_before_seconds`. |
| `renew_before_seconds` | 7 days | Renewal starts this long before expiry. Below the lifetime. |
| `rpc_timeout_seconds` | `30.0` | Timeout of one peer request. |
| `lease_grace_seconds` | `2.0` | Extra wait before an expired lease changes holder. |



Every duration must be above 0. An invalid value raises `NetworkConfigError` when the
application is constructed. Without `network=`, `self.network` raises
`RuntimeError("Node network is disabled. Pass network=Network(...) to Stackemic.")`.

In a composed application, a `merge` child runs on the root's node: set `network=` on the
root. The child hands its declarations over with `network_contribution=NetworkContribution(...)`,
which takes `queues`, `scopes`, `live`, `admin_written`, `expose`, `lease_permissions`,
`advertised_keys`, `services`, `labels`, `admission`, `advertise`, and `routing`. A `preserve` child is its own node or
stays local: see [Application Composition](../05-composition/06-application-composition.md).

### Roles and permissions

`roles` names roles or permissions of `Stackemic(access=...)` (see
[Policies](06-request-policies.md)). The certificate holds the permissions
that they give, and `admin` can create the network. An undeclared name raises
`NetworkConfigError` at network start, so declare the same `access` on every node.

## Peer calls and `expose`

A node calls only endpoints that the target lists in `expose`, and only with a permission
of the route's `permissions=`. `count` needs `admin`, so only the admin node can call it.
In an endpoint:

```python
status = await self.network.call(node_id, Readings.count)          # {"machine": "worker", "rows": 1}
status = await self.network.stack(node_id, Readings).count()       # same call, typed form
```

| Rule | Result when broken |
| --- | --- |
| `expose` lists a mounted endpoint that has `permissions=`. | `NetworkConfigError` at network start |
| A file route (`-> DownloadFile`) is not exposed. | `NetworkConfigError` at network start |
| The target exposes the route. | `PeerCallError`, code `peer_unauthorized` |
| The caller certificate has a permission of the route. | `PeerCallError`, code `permission_denied` |
| `call` for a plain route, `open_stream` for SSE and WebSocket. | `ValueError`, before any traffic |
| The target is another node. | `ValueError`: run the endpoint locally |

A failed endpoint raises `PeerCallError` with the remote `code`, `message`, and `status`.
A refusal between nodes of different versions names them.

Inside the called endpoint, `self.current_user` is a `PeerPrincipal`: `node_id`, `granted`,
`tenant`, and `certificate`. A caller certificate with a tenant runs the endpoint in that tenant.

### Peer streams

Add to `Readings`, and add `Readings.ticks` to `expose`:

```python
    @STREAM  # imports: STREAM, AsyncIterator from collections.abc
    @POST(permissions=["admin"])
    async def ticks(self, upto: int = 3) -> AsyncIterator[dict[str, int]]:
        for n in range(upto):
            yield {"n": n}
```

From another endpoint:

```python
async with self.network.stack(node_id, Readings).ticks(upto=3) as values:
    ticks = [item async for item in values]      # [{"n": 0}, {"n": 1}, {"n": 2}]

async with self.network.open_stream(node_id, Readings.ticks, {"upto": 2}) as channel:
    async for event in channel.events():         # PeerEvent(event=None, data={"n": 0}) ...
        ...
```

| Form | Gives | A remote `error` event |
| --- | --- | --- |
| `stack(node, S).sse_method()` | The yielded values | Raises `PeerCallError` |
| `stack(node, S).websocket_method()` | A `PeerChannel` | Stays an event |
| `open_stream(node, endpoint, payload)` | A raw `PeerChannel` | Stays an event |

`payload` is the path parameters of a WebSocket route or the request payload of an SSE route.
`open_stream` also works with `await`. A method that is not exposed raises `PeerCallError`
(`peer_unauthorized`).

A `PeerChannel` has `send_text`, `send_bytes`, `receive`, `events`, `close`, `abort`,
`async for`, `async with`, and `node_id`, `path`, `close_code`, `close_reason`, `closed`.
`receive()` returns a `PeerMessage` and raises `PeerStreamClosed(code, reason)` after the peer
closes. Iteration ends quietly for 1000 and 1001. An SSE route takes no messages (close 1008).

| Close code | Meaning |
|---|---|
| 1000 | Normal close. |
| 1001 | Going away: the node stops or the caller aborts. |
| 1002 | Protocol error, for example invalid UTF-8 in a text frame. |
| 1006 | The stream ended without a close frame. The node never sends it. |
| 1008 | Policy: the peer sent a message the route does not take. |
| 1009 | Message too big. |
| 1011 | Internal error. |
| 1013 | Try again later. |
| 4000 | Idle: no frame arrived within `stream_idle_timeout_seconds`. |
| 4001 | Revoked: the certificate of the peer is revoked. |
| 4002 | Superseded: a newer certificate replaced the one of the peer. |
| 4003 | Expired: the certificate of the peer expired. |

Stopping a node closes every open client channel with code 1001 before the peers stop.
The server channel of a streaming route has no idle timeout, because its client never sends.

| Refusal of a stream | Code on `PeerCallError` |
| --- | --- |
| Too many streams (64 open at once; for a light session, `light_stream_budget`) | `stream_limit` (429) |
| Unavailable | `service_unavailable` (503) |
| A WebSocket handler closes before it accepts | `websocket_refused` (403, 404, 503, the status of a client error, or 500) |
| Not allowed, or a bad request | `peer_unauthorized`, `protocol_invalid` |

A revocation closes the peer's streams with 4001, a superseded or expired certificate with
4002 or 4003. Node stop ends all streams.

## Local or network

Every item that can go to peers has one scope, set with `network=` on the item or
`__network__` on a model class. The default is `"local"`: an application that declares
nothing shares nothing.

| Item | Declaration | Network values | `"network"` means |
|---|---|---|---|
| Model table | `__network__` | `"owner"`, `"multi_writer"` | `"multi_writer"` |
| Model without a table | none: it has no rows to share | none | `"local"` |
| Vector index | `__network__` on the `VectorModel` | `"multi_writer"` | `"multi_writer"` |
| Plugin table | `PluginTable(network=...)` | `"owner"`, `"multi_writer"` | `"multi_writer"` |
| Files location or folder | `Files(network={...})` | `"multi_writer"` | `"multi_writer"` for `data` and `roaming` |
| Job and its schedule | `@job(queue=...)` | a queue name | `"default"` |
| One job call | `self.jobs.enqueue(..., queue=...)` | a queue name, only for a job with a network queue | not applied |

The first value that exists wins:

```text
call value ─▶ Network(scopes=) ─▶ item declaration ─▶ Network(scope=) ─▶ "local"
```

Read the resolved values in `api.config.to_dict()["network"]` (files and plugin tables), in
the `network` entry of each model, and in the `queue` entry of each job record.

A model without a table, such as the model of a stack that has only routes, is `"local"` in both
modes. Do not declare a network scope on it: `__network__ = "owner"` or `"multi_writer"` raises
`NetworkConfigError` when the application is built.

## Replicate tables

A model with `__network__ = "owner"` or `"multi_writer"` converges across the nodes, as
`Readings` does. The model needs the single string key `id` of every Stackemic model.
Framework tables cannot be scoped. Vector models take `local` or `multi_writer`
([Add vector retrieval](04-vectors.md)).

| Policy | Who may write | Conflicts |
|---|---|---|
| `owner` | The node that created the row. Others raise `NotOwnerError` before SQL. | A change from another node is discarded. |
| `multi_writer` | Any node. | The last writer wins for each column (hybrid logical clock). A delete beats a concurrent update; a newer insert revives the row. |

**Write replicated tables through ORM sessions only.** Core `insert()`, `update()`, `delete()`,
ORM bulk statements, and writing SQL (also `text()`, `exec_driver_sql`, a CTE, or
`REPLACE INTO`) raise `ReplicationWriteForbidden`. Reads are allowed. A raw DBAPI cursor,
another connection to the file, and DDL are not checked.

Every class mapped to a replicated table records its changes, also a class imported twice
or rebuilt by a factory refresh.

After a commit, a node sends its peers a notice (`repl.nudge`) with its log positions, and a
peer that is behind pulls (`repl.pull`). A repair round every `sync_interval_seconds` reads
every peer log, so a lost notice costs only time.

### Run an endpoint on the row owner

For an `owner` model, `call_owner` runs an endpoint where the row lives. Say `Note` is an
`owner` model that exposes `Note.rename`:

```python
owner = self.network.owner_of(Note, row_id)          # node ID of the owner
await self.network.call_owner(Note, row_id, Note.rename, {"id": row_id, "name": "b"})
# {"name": "b", "renamed_on": "worker"}   (what Note.rename returns)
```

| Point | Behaviour |
| --- | --- |
| Endpoint | In `expose`, and the caller has a permission of the route. |
| This node owns the row | Runs here, with the same JSON data and errors as a remote run. |
| Tenant | That of the calling node's certificate, not of the request. |
| Unknown, deleted, or other-tenant row | `OwnerUnknownError` |
| A stream endpoint, or `owner_of` on a model that is not `owner` | `ValueError` |
| `owner_of` with a value that is not a model class | `TypeError` |

### Data permissions

`data_permissions` names the permissions that handle replicated data.

| Node or origin | Replicated tables it reads and writes |
|---|---|
| Has one of `data_permissions` | All of them. |
| Has none | Only the revocation, lease, and blob holder tables. |

Use the same value on every node, because it is part of the replication plan digest. A node
drops and logs other changes from an origin without a data permission. After you change
the value, a node reads every peer log again and gets the dropped changes.

When client nodes own rows, such as requests to runners, add `client`:

```python
Network(transport=transport, roles=("client",), data_permissions=("admin", "client", "runner"))
```

### Rows that only the admin writes

`Network(admin_written=(Model, ...))` marks replicated tables that only the admin node
writes. A node does not apply a change of such a table from any other origin. Each model
needs a scope (`owner` or `multi_writer`), or network start raises `NetworkConfigError`.

### Live tables

A live table converges before all other replicated tables. Keep live tables small.

```python
Network(transport=transport, roles=("runner",), live=(Presence,),
        scopes={Presence: "multi_writer", Report: "multi_writer"})
```

A live model needs a scope. A model without a table, a framework table, or a vector model
raises `NetworkConfigError`.

Changes of one transaction apply in one database transaction. One live row makes its whole
transaction live, and a referenced parent row travels with it.



| Path | Expected delay of a live change |
|---|---|
| Direct | One notice debounce (30 ms), one round trip, and the apply. |
| Through one relaying node | Add the round trip and apply of that node. |
| Bulk write to a live table | Correct, but slow. |



### Trust and tenants

| Check | Result |
| --- | --- |
| A change has a missing or wrong signature of its origin node | Dropped. |
| The certificate of the origin is not known yet | The change waits in quarantine. Pull answers carry certificates. |
| The origin has a tenant certificate | It writes only changes of that tenant; its node drops other tenants. |
| Tenant label and tenant column differ | Stored, not applied, logged. |
| A revoked node's signed change arrives through another member | Applied. Revoke the forwarding members too. |

One admin key, `network.key`, signs the network. It cannot be rotated: back it up. An
`owner` row belongs to the node whose insert is known first; two signed first inserts of
one key give an order-dependent owner.

A change larger than `max_message_bytes` less 16 KiB raises `ReplicationWriteForbidden`
at flush. A node with a smaller limit cannot read past a larger change.

| Pull answers | Rule |
| --- | --- |
| Too slow | The node halves the size that it asks that peer for, never below 64 KiB. |
| In time | It doubles the size again, up to `max_message_bytes`. |
| Failed | It waits, doubling from `sync_interval_seconds` to 30 s with a random part, and logs a warning. |

### Rows that are missing from the change log

A write that bypasses capture, such as a raw cursor, commits without a change record. At
network start and every 30 heartbeats, the owner compares its `owner` rows with its own
changes and records the difference:

| Stored row | Its own changes say | The owner records |
|---|---|---|
| Present | No insert, or a newer delete | An insert |
| Present | Other column values | An update of those columns |
| Gone | No delete | A delete |

Replicas then take the owner's stored value. The node logs the table and row count
([Operate a Node Network](../09-operate/10-node-network.md)).

### Quarantine

A change that cannot apply yet waits and is retried. Inspect it from any process, also
where the network does not run:

```python
for item in self.network.quarantine.summary():      # tuple[QuarantineSummary, ...]
    print(item.origin, item.waiting, item.reasons, item.oldest_first_seen_at)
self.network.quarantine.list(origin=node_id, reason="schema_mismatch", limit=100)
self.network.quarantine.discard(origin=node_id, fingerprint=old_fingerprint)
```

The command line has the same: `stackemic network quarantine list|discard`.

| Member | Detail |
| --- | --- |
| `list(origin, table, reason, fingerprint, limit=100)` | `QuarantinedChange` items: `origin`, `sequence`, `table`, `primary_key`, `op`, `reason`, `schema_fingerprint`, `attempts`, `first_seen_at`, `next_attempt_at`. |
| `discard(..., everything=False)` | Returns the count. Needs a selection or `everything=True`, and no uncommitted writes. |

| A change waits because | It leaves when |
| --- | --- |
| Its row is missing, a certificate is missing, or a clock is too far ahead | A retry applies it (after 10 s, doubling to 1 h). |
| Another schema (`schema_mismatch`, `unknown_table`) | This node runs that schema. Dropped if its origin now runs your plan. |
| An earlier change of the same origin and row waits (`blocked`) | That change leaves. |

| Quarantine bound | Value |
| --- | --- |
| Per origin, and for origins without a certificate | 1000 changes each |
| Age | Removed after 30 days |
| An applied change or a stored certificate | Waiting changes are due at once |

| Event | What the node does |
| --- | --- |
| Start under a new plan | Records its earlier values again; each keeps its first clock, so a newer value wins. |
| The cap removes changes, or the plan changes | Reads every peer log again (for the cap, at most hourly). |
| A node joins late | Rebuilds from the changes that peers hold; there are no snapshots. |

### Replication events

Events go to the `network.replication` topic of the live feed
([Streaming and WebSockets](09-streaming-and-websockets.md)), keyed by node ID, with `kind`,
`application_version`, `replication_digest`, `table`, and `reason`.

```python
# in a Stack class; LiveMessage comes from stackemic.live
@WEBSOCKET("updates", message_type=LiveMessage)
async def updates(self, websocket: WebSocketConnection):
    await self.live.stream(websocket, ["network.replication"])
```



| `kind` | Raised when | Fields |
| --- | --- | --- |
| `replication_blocked` | Changes start to wait; at most hourly per origin, table, reason. | `table`, `reason` |
| `upgrade_required` | A peer runs a newer release. | `application_version`, `replication_digest` |
| `peer_outdated` | A peer runs an older release. | `application_version`, `replication_digest` |
| `release_collision` | A peer has your version with another replication plan. | `application_version`, `replication_digest` |



A release event comes once for each new set of peer versions.

## Capacity and routing

`Network(capacity=NodeCapacity(...))` measures the machine and its graphics cards, counts the
reservations, and publishes the free capacity to the other nodes. A node without `queues` does this
too, and it takes only the jobs that are pinned to it. A node that has not joined a network measures
and reserves for its own work.

```mermaid
flowchart LR
    M["Machine: CPU, memory, disk, battery"] --> L["Ledger"]
    G["Graphics cards: free memory of each card"] --> L
    J["Running jobs and reserved work"] --> L
    L -->|in steps| R["Member record"]
    R --> P["NodeView.resources on each peer"]
    P --> S["Routing strategy and rank"]
```

| `NodeCapacity` field | Default | Meaning |
| --- | --- | --- |
| `max_cpus`, `max_memory_bytes` | `None`: the whole machine | The CPUs and memory that jobs may use |
| `gpu_slots` | `0` | Job slots on the GPU |
| `calm_load`, `calm_seconds` | `0.25`, `60.0` | When the node counts as calm |
| `sample` | `None` | A function that returns a `ResourceSample` in place of the machine reader |

Three more fields are for [graphics cards](#graphics-cards).

- With `max_cpus`, other programs use the CPUs outside the limit first. With `max_cpus=4` on 32
  CPUs, 6 used CPUs still leave 4 for jobs.
- Your own `sample` gives the use of the `max_cpus` CPUs, for example of one container.
- A `sample` that raises or returns an invalid value keeps the last one. Stackemic logs the first
  failure.

`NodeView.resources` is a `NodeResources`. A field is `None` when the value is not known.



| Field | Meaning |
| --- | --- |
| `slots_free` | Free job slots |
| `cpus_total`, `cpus_free` | The CPUs that jobs may use, and those that the reservations and the measured load leave |
| `memory_total_bytes`, `memory_free_bytes` | The same for memory |
| `gpu_slots_free` | `gpu_slots` less the reserved slots |
| `cards` | The graphics cards, at most 16. `()` is no card, and `None` is not known |
| `disk_total_bytes`, `disk_free_bytes` | Size and free space of the volume with the key directory. The machine can have other volumes |
| `disk_busy` | The share, from 0.0 to 1.0, of the time since the last reading in which the busiest physical disk had work. On macOS it is an upper limit, because it adds the time of operations that run at the same time. `None` at the first reading |
| `cpu_waiting`, `memory_waiting` | Linux pressure, `some avg10`, in percent |
| `on_battery`, `metered` | State of the power and of the connection |
| `calm` | True when no local job runs, the CPU load stayed at most `calm_load` (a share of the measured CPUs) for `calm_seconds`, and the node is not on battery or metered |



Measured values move in steps of 5 % of the total for CPU, memory, and each card, 1 GiB for the free disk space,
0.05 for `disk_busy`, and 5 points for pressure. So a steady load makes no new member record.

### A strategy in `network.py`

```python
# src/myapp/network.py
from stackemic import Network
from stackemic.access import Access
from stackemic.adapters.iroh import Iroh
from stackemic.mesh import JobOffer, NodeCapacity, NodeView, most_room

def plugged_in(offer: JobOffer, node: NodeView) -> float | None:
    if node.resources.on_battery:
        return None
    return most_room(offer, node)

access = Access(permissions=("client", "runner"))

network = Network(
    transport=Iroh(),
    roles=("runner",),
    queues=("runner",),
    job_permissions=("client",),
    claim_permissions=("runner",),
    capacity=NodeCapacity(max_cpus=8),
    routing=plugged_in,
)
```

```python
# src/myapp/app.py
from stackemic import JobsConfig, Stackemic
from stackemic.databases import SQLite

from .domains.render.stack import Render
from .network import access, network

api = Stackemic(
    "render-farm",
    stacks=[Render],
    database=SQLite("render.db"),
    jobs=JobsConfig(),
    access=access,
    network=network,
)
app = api.app
```

```python
# src/myapp/domains/render/stack.py
class Render(Stack(BaseModel)):
    name: str

    @job(queue="runner", requirements={"cpus": 4})
    async def frame(self, run_id: str) -> None:
        async with self.job.finish("succeeded", "done", {"run_id": run_id}):
            pass

    @GET("placements")
    def placements(self) -> list[str]:
        ranked = self.network.rank(Render.frame)
        for placement in ranked:
            print(placement.node_id[:8], placement.fits, placement.score, placement.reason)
        return [placement.node_id for placement in ranked if placement.fits]
```

- `rank(operation, requirements=None, strategy=None)` takes a `@job` method or an endpoint method.
  The nodes that fit come first, then the highest score, the shortest round trip, and the node ID.
  An endpoint that is not a job has no queue. Use the first node for a direct call with
  `self.network.call`.
- `self.network.jobs.explain(job_id)`, on the origin of a queued job, gives the same list with the first
  reason why a node does not fit: offline, another application, no published capacity, the queue, a
  label, no free job slot, CPU, memory, GPU slots, graphics memory, or the strategy. It gives `()` for a job that no longer waits.
- A node that is at least half free counts as fitting for a job that asks for more CPUs than it has free.

### Reserve capacity for other work

```python
with self.network.capacity.reserve(cpus=2, memory_bytes=1024**3):
    train()
```

The reservation counts at once, whether it fits or not, and ends with the block, also after an error.
Without `capacity`, `reserve` raises `RuntimeError`.
A CLI command runs in its own process, and its reservation counts on the running node all the same. The node frees
it when the block ends or when the process of the command stops.

### Graphics cards

Stackemic lists the graphics cards of every vendor, also those that are a part of the processor. It needs no
other package:



| System | Cards | Source of the memory |
| --- | --- | --- |
| Linux, Windows | NVIDIA | The library of the driver |
| Linux | AMD | The files of the driver `amdgpu` |
| Linux | Intel | The driver `xe` or `i915`. The process needs access to `/dev/dri/renderD*`, usually with the group `render`. Some kernels hide the used memory without the right `CAP_PERFMON` |
| Windows | AMD, Intel, and others | DXGI and the performance counters of Windows |
| macOS | Apple silicon | The memory of the machine |
| macOS on an Intel processor | AMD, Intel | The values of the graphics driver, which Apple does not document |



The readers for Intel cards and for Macs with an Intel processor are tested only with simulated cards.

A card whose memory cannot be read stays in the list, with `total_bytes` and `free_bytes` as `None`. It gives
no graphics memory, unless you set `max_gpu_memory_bytes` for it. Each `GraphicsCard` in `NodeView.resources.cards` has these fields:



| Field | Meaning |
| --- | --- |
| `id` | A stable ID on its node: the UUID of an NVIDIA card, or the PCI address of another card, for example `pci-0000:0d:00.0` |
| `name`, `vendor` | For example `NVIDIA GeForce RTX 5060 Ti` and `nvidia`. The vendor is `nvidia`, `amd`, `intel`, `apple`, or `None` for another one |
| `total_bytes` | The memory that reservations may use |
| `free_bytes` | What the reservations and the measured use leave of it |
| `shared_memory` | True when the card uses the memory of the machine. Then never add `free_bytes` to `memory_free_bytes`: they are the same bytes. `None` is not known |



A card in the processor can have two parts of memory: one that the firmware sets apart for it, and one that it
shares with the machine. Stackemic reports the larger part, and `shared_memory` tells which one it is.

`NodeCapacity` has three fields for the cards:



| Field | Default | Meaning |
| --- | --- | --- |
| `max_gpu_memory_bytes` | `None`: the whole card | The part of each card that reservations may use: one value, or a value by card ID |
| `card_readers` | `None`: the readers of Stackemic | Your own readers in their place. A reader is a function that returns `GraphicsCard` values |
| `card_interval_seconds` | `10.0` | How often the cards are read |



A reader returns `()` when the machine has no such card, and raises when it cannot tell. After an error, the
node keeps the last cards of that reader, and Stackemic logs the first failure.

On Apple silicon, the card can use the whole memory by default. macOS can give less to one process, so set
`max_gpu_memory_bytes` when your programs reach that limit.

### Reserve graphics memory

`try_reserve` reserves all of a demand or nothing, and never waits. The graphics memory is always on one card:

```python
# src/myapp/domains/models/stack.py
from typing import Any

from stackemic import POST, BaseModel, Stack

from .engine import load_model  # your own code

GIB = 1024**3
LOADED: dict[str, Any] = {}  # model name to its model and its reservation

class Model(Stack(BaseModel)):
    name: str

    @POST("load")
    def load(self, name: str) -> dict[str, str | int | None]:
        held = self.network.capacity.try_reserve(gpu_memory_bytes=8 * GIB)
        if not held:
            return {"refused": held.reason, "largest_free": held.largest_free_gpu_memory_bytes}
        try:
            LOADED[name] = (load_model(name, held.card_id), held)
        except BaseException:
            held.release()
            raise
        held.loaded()
        return {"card": held.card_id}

    @POST("unload")
    def unload(self, name: str) -> None:
        model, held = LOADED.pop(name)
        model.close()  # free the memory first
        held.release()
```

On a card of 16 GiB, of which other programs use 5 GiB, the second model gets a refusal until the first one
is gone:

```python
print(await api.astack(Model).load(name="small"))   # {'card': 'GPU-b9707215-de05-01cd-b12c-2f32c5455d86'}
print(await api.astack(Model).load(name="other"))   # {'refused': 'not enough graphics memory', 'largest_free': 3221225472}
await api.astack(Model).unload(name="small")
print(await api.astack(Model).load(name="other"))   # {'card': 'GPU-b9707215-de05-01cd-b12c-2f32c5455d86'}
```



| Member | Effect |
| --- | --- |
| `held.card_id` | The card that gives the memory. For a new process on an NVIDIA card, set `CUDA_VISIBLE_DEVICES` to it |
| `held.loaded()` | Tells that the memory is in use now |
| `held.release()`, or the end of `with` | Frees the reservation. Free the memory of the card first |
| `refused.reason` | Why nothing was reserved. A refusal is false in a condition |
| `refused.largest_free_gpu_memory_bytes` | The most that one card can give now |



- `try_reserve` takes `cpus`, `memory_bytes`, `gpu`, `gpu_memory_bytes`, `gpu_vendor`, and `card_id`.
- Without `card_id`, the node chooses the card, as the diagram below shows.
- `gpu_memory_bytes` needs no GPU slot. It cannot go together with more than one slot.
- A reservation is a count. It does not stop a process that uses more than it reserved.
- A reservation from a worker process or a CLI command ends when that process ends, also when a server that it
  started still runs. Reserve for a long-lived server from the main process.

Name the vendor when your code runs only on its cards. A model that needs CUDA cannot use an AMD card:

```python
held = self.network.capacity.try_reserve(gpu_memory_bytes=8 * GIB, gpu_vendor="nvidia")
print(held.card_id if held else held.reason)   # GPU-b9707215-de05-01cd-b12c-2f32c5455d86
```

```mermaid
flowchart LR
    A["All cards"] --> B["Cards of gpu_vendor, if given"]
    B --> C["Cards with enough free memory"]
    C --> D{"A card with its own memory?"}
    D -->|yes| E["The one with the least free memory"]
    D -->|no| F["A card that uses the memory of the machine"]
```

The least free memory that fits leaves the large room in one piece.

A model needs some seconds to load. Its memory is reserved, but the card does not show it as used
yet. So the node counts it as pending:

```mermaid
flowchart LR
    A["try_reserve: 8 GiB pending"] --> B["The model loads"]
    B --> C["loaded()"]
    C --> D["Next measurement shows the use"]
    D --> E["Nothing is pending"]
```

The free memory of a card is the smaller of two values:

- its limit less the reservations;
- the measured free memory less the pending bytes.

For example, other programs use 5 of 16 GiB. After a reservation of 8 GiB, the card has 3 GiB free,
not 8. A reservation that never calls `loaded()` stays pending, so its memory counts twice after the
load.

Call `loaded()` when the memory is at its largest. When it grows later, give the bytes in use, for
example `held.loaded(gpu_memory_bytes=6 * GIB)`, and call it again after the growth.

### Send a job to the node that holds its model

Stackemic does not know which model is in memory, and `most_room` prefers a node with more free memory. To use
a loaded model again, advertise the names of the loaded models, and score the nodes with your own strategy:

```python
# src/myapp/network.py
from stackemic import Network
from stackemic.adapters.iroh import Iroh
from stackemic.mesh import JobOffer, NodeCapacity, NodeView, most_room
from stackemic.mesh.resources import JobDemand

from .domains.models.stack import LOADED

def model_first(offer: JobOffer, node: NodeView) -> float | None:
    if offer.requirements["model"] in node.advertised.get("models", ()):
        return 2.0  # more than any score of most_room
    room = JobDemand(gpu_memory_bytes=offer.requirements["model_bytes"])
    return most_room(offer, node) if node.resources.fitting_cards(room) else None

network = Network(
    transport=Iroh(),
    roles=("runner",),
    queues=("runner",),
    job_permissions=("client",),
    claim_permissions=("runner",),
    capacity=NodeCapacity(),
    advertise={"models": lambda: sorted(LOADED)},
    routing=model_first,
)
```

The job names its model with `requirements={"model": "small", "model_bytes": 8 * GIB}`. These are keys of your
application, so the job reserves no graphics memory: the reservation of the model already counts it. When the
model is not loaded, the job calls `try_reserve` before it loads the model, and it must accept a refusal.

## Routed jobs from any node

A `@job(queue=...)` runs on a node that pulls that queue
([Durable Jobs](05-durable-jobs.md)). The origin, the node that enqueued it,
holds its status. Any node of the application reads or cancels it:

```python
handle = await self.jobs.aenqueue(Build.run, {"image": "app"}, idempotency_key="build-1")
await Session.acommit()  # a peer wait refuses uncommitted writes
status = await self.network.jobs.get(handle.id, origin=handle.origin_node)      # JobStatus | None
status = await self.network.jobs.cancel(handle.id, origin=handle.origin_node, reason="user")
```

| Point | Behaviour |
| --- | --- |
| `origin` is this node | Reads or cancels the local dispatch row. |
| Answer `None` | No such routed job (local jobs are not routed), or another tenant's job. |
| Result | `JobStatus.result`, sent with the final report. Poll `get` to wait. |
| Errors | `NetworkTransactionError` with uncommitted writes, `NetworkNotRunningError`, `PeerUnavailableError` if the origin is offline, `PeerUnauthorizedError` from another application. |
| Cancel | The runner learns it on its next renew. |
| Events | Each state change is an event on the `jobs` topic. |

`self.network.jobs.explain(job_id)` tells why a queued job fits each node or not: see
[Capacity and routing](#capacity-and-routing).

`self.network.jobs.admission_changed()` tells this runner that it has room again, so it asks
for refused jobs at once.

The origin pushes a new member record on each enqueue, `jobs.move`, or expired claim. Runners
of that queue then ask; after a move, also those that refused the job. A failed ask doubles the wait from 1
to 30 seconds.

A runner is offered only the jobs of operations whose queue is not `local`, so it declares
`@job(queue=...)` or a network scope for each operation that it runs. Placement matches operation IDs
only; payload compatibility is an application rule. A runner claims a routed job from an origin
only when the origin session certificate has a permission of the runner `job_permissions` and no tenant.

## Transfer files

A node stores bytes as a blob and passes a small `BlobRef` to others. Add to
`Readings`, with `Readings.load` in `expose`:

```python
    @POST(auth=False)
    async def publish(self, text: str, node_id: str):
        ref = await self.network.blobs.put(text.encode())        # bytes or a Path
        return await self.network.call(node_id, Readings.load, {"sha256": ref.sha256, "size": ref.size})

    @POST(permissions=["admin"])
    async def load(self, sha256: str, size: int):
        path = await self.network.blobs.fetch(BlobRef(sha256, size))  # from stackemic.mesh
        return {"node": NODE, "text": path.read_text()}
```

`POST /readings/publish` with `text` `hello` answers:

```json
{"node":"worker","text":"hello"}
```

To keep files equal on every node without handling blobs, share a files API location:
[Files](16-files.md). To store a ref in a replicated row, use a `BlobRefType` column: `mapped_column(BlobRefType(), nullable=True)`.

| `self.network.blobs.` | Does |
| --- | --- |
| `await put(path_or_bytes)` | Store; return the `BlobRef`. A `str` is refused. |
| `await fetch(ref, nodes=None)` | Get the file; holders first, or only `nodes`, in order. |
| `has(sha256)`, `path(sha256)` | Local presence and read-only file. |
| `holders(sha256)` | Other nodes that hold it. |
| `await delete(sha256)` | Delete the local blob. |
| `await put_tree(dir)` | Store a directory; return the manifest ref. |
| `await fetch_tree(ref, destination, nodes=None)` | Recreate it, whole or not at all. |
| `read_collection(ref)` | Read a manifest that this node holds. |
| `await pin(sha256)`, `await unpin(sha256)` | Protect from collection, or stop. |

The awaited methods write a database record, so they raise `NetworkTransactionError` while
the request or job holds uncommitted writes. Call them before writing rows, or after
`Session.commit()` ([Session and Database](../04-basics/03-session-and-database.md)). In a durable job,
call them outside `checkpoint()` and `finish()`.

A served node keeps blobs also before it joins a network, so the same code works on one machine.
After the join, the other members learn which blobs it holds and can fetch them.

| Call | `joined` | `not_joined` or `membership_invalid` |
| --- | --- | --- |
| `put`, `put_tree`, `has`, `path`, `read_collection`, `pin`, `unpin`, `delete` | Works on the blobs of this node | The same |
| `fetch`, `fetch_tree` of blobs that this node holds | Returns the local file | The same |
| `fetch`, `fetch_tree` of a blob that this node does not hold | Downloads it from a member | Raises `MembershipError` |
| `holders` | The other nodes that hold the blob | Nodes known from an earlier membership, else none |

| Blob transfer | Rule |
| --- | --- |
| Name | SHA-256 of the bytes. |
| Pieces | At most 1024, each at least 1 MiB; the layout depends only on the size. |
| Piece list | The one that most of up to three peers return. |
| Download | Up to `blob_fetch_peers` peers; each piece is checked, and a fetch resumes. |
| Result | The file appears only after the whole SHA-256 matches. |
| Wrong piece or list | That peer is not used again, so it costs at most one piece. |

| Directory transfer | Rule |
| --- | --- |
| Format | A manifest blob names the file blobs (`path`, `sha256`, `size`, `executable`) and empty directories. |
| `put_tree` refuses | Symbolic links, other file types, and paths with `:` (`ValueError`). |
| `fetch_tree` | Four files at a time into a staging directory, then a rename. On error the staging directory is removed. |
| `destination` | Must not exist (`FileExistsError`). |
| Manifest limits | Relative `/` paths of at most 1024 characters, 100 000 entries, 16 MiB. |

| Holders and collection | Rule |
| --- | --- |
| Holders | A replicated table records them; `fetch` asks them first, by direct path and round-trip time. |
| `blob_store_max_bytes=N` | Above `N`, the oldest unpinned blobs are deleted. |
| Safe delete | Only when another node holds it for every tenant record, so the only copy for a tenant stays. |

| Blobs and tenants | Rule |
| --- | --- |
| Inside a tenant scope | `put` stores for that tenant; `has`, `path`, `fetch`, `delete` see its blobs and the shared ones. |
| A node with a tenant certificate | Reads from peers only those blobs. |
| A fetched blob | Keeps the tenant under which its source holds it. |

`has` and `path` only read, so they also work while the request holds uncommitted writes.

## Forward a service

A node lists local TCP services in `services`; another node opens a local port that tunnels
to one. In `app.py`, let the admin node offer its own HTTP port:

```python
services={"web": Service(target="127.0.0.1:8701", permissions=("runner",))},  # in Network(...)
```

On the worker (with `import httpx`):

```python
async with self.network.forward(node_id, "web", allow_local_users=True) as forward:
    async with httpx.AsyncClient() as client:
        response = await client.get(f"http://{forward.address}/readings/all")
# response.json() == [["worker", 21.5]]
```

| `forward(node_id, service, ...)` | Effect |
| --- | --- |
| `port=9000` | Listen on this local port (default: a free one). |
| `unix_path=Path(...)` | Listen on a Unix socket instead. |
| `allow_local_users=True` | Required for TCP: every local OS user can reach the port. |

`forward` works with `async with` and `await`; close it with `await forward.close()`.

| `Service(...)` | Rule |
| --- | --- |
| `target` | `127.0.0.1`, `localhost`, or `[::1]` with a port, or `NetworkConfigError`. A node is never an open proxy. |
| `permissions` | The caller needs one of them. |
| `tenants` | Tenants that may open it; certificates without a tenant may if permitted. |

An unreachable target gives the refusal `service_unavailable`. The tunnel is raw TCP.

A TCP forward binds `127.0.0.1` only, so rely on the service's authentication or use
`unix_path`. That is POSIX only, with a socket of mode `0600` from before it listens.
An existing path raises `FileExistsError`. Forwards close at node stop.

## Use the network from an endpoint

| `self.network.` | Gives |
| --- | --- |
| `node_id` | This node's ID: 64 lowercase hex characters. |
| `running` | `True` only where the network runs. |
| `state` | `joined`, `not_joined`, `membership_invalid`, or `stopped`. |
| `membership_reason` | Why the membership is unusable, else `None`. |
| `membership` | `MembershipState`: `state` (`member`, `revoked`), `reason`, `revoked_at`, `refused_by`. |
| `is_admin`, `holds_data` | Whether this node is the admin, or holds replicated data. |
| `member_status(certificate_json)` | `MemberStatus`: `node_id`, `permissions`, `tenant`, `state` (`valid`, `revoked`, `superseded`, `expired`, `invalid`). |
| `nodes()` | `NodeView` of every known node. |
| `advertise(key, value)` | Publish a small value. |
| `rank(operation)` | `Placement` for each node, the best one first. |
| `capacity.reserve(...)`, `capacity.try_reserve(...)` | Count work that is not a job. |
| `light_sessions()`, `light_members()` | [Light members](#see-the-light-members). |
| `call`, `stack`, `call_owner`, `open_stream`, `forward` | Work on other nodes. |
| `blobs`, `jobs`, `quarantine` | Files, routed jobs, waiting changes. |

The network runs only in the process that serves the application: an ASGI server, such as
`stackemic run`, or the runtime service. Serve live network endpoints over HTTP or MCP, not as
CLI commands, or give the command `run_in="service"`. That command runs its endpoint in the runtime
service: see [Typer](../08-adapters/04-typer.md), section "Choose the process of a command".

| Situation | Behaviour |
| --- | --- |
| Another process, such as a CLI worker (`state` is `stopped`) | `node_id`, `running`, `state`, `membership_reason`, `holds_data`, `is_admin`, `quarantine`, `jobs.admission_changed()`, `light_members()`, `capacity`, and `owner_of` work. The rest raises `NetworkNotRunningError`. |
| Served before join (`not_joined`) | Peer work, routed jobs, and leases raise `MembershipError`: `Node has not joined a network; run stackemic network join`. |
| Unusable membership (`membership_invalid`) | The same, with `membership_reason` and the repair. |

In both membership states, local writes, jobs, endpoints, and the blobs that this node holds keep
working. The causes and
repairs are in [Operate a Node Network](../09-operate/10-node-network.md).

A node is `revoked` when its revocation list names it, or a peer refused it with
`peer_revoked` (then `refused_by` is that peer). On a revoked node, every peer shows as
`dead`, so read `membership` to tell this from offline peers.

These members work from any event loop. The peer work runs on the loop of the node
network, and so do the methods of a channel or forward that other code opens.

### Database connections during a peer wait

`call`, `call_owner`, `stack`, `open_stream`, `forward`, `jobs`, and `blobs` free the
request's database connection before they wait. A read-only request gets it back later; a
request with uncommitted writes gets `NetworkTransactionError`. So a silent peer never
exhausts the pool: each wait ends with `PeerUnavailableError` within `rpc_timeout_seconds`.

```python
@GET
async def remote_status(self, node_id: str):
    rows = Session.query(Readings).count()           # a read: the transaction ends before the call
    # call this on the admin node: count needs the admin permission
    status = await self.network.call(node_id, Readings.count)
    return {"local": rows, "remote": status}
```

The node network never makes a synchronous database call on its event loop.

| Work | Where it runs |
| --- | --- |
| Revocation list | In memory; read at start, on each heartbeat (in a worker thread, one read at a time, not awaited), after replication applies a revocation, and on `NetworkRuntime.revocations_changed`. |
| A failed revocation read | The list in memory stays. |
| Address book, peer certificates | One ordered store task in a worker thread; start and stop flush it. |
| Every other handler | `asyncio.to_thread`. |

Keep the heartbeat read: a CLI process cannot notify a node that a plain ASGI server runs.
`tests/integration/network_loop_guard.py` fails a test that checks out a pooled connection
on the event loop.

## How nodes stay connected

A node holds sessions with `view_size` peers, its **active view**, and learns about the
others by gossip. A network of at most `view_size + 1` nodes is a full mesh.

- **Active view.** The view holds `view_size` targets: the nearest half (lowest
  round trip time, direct path first) and a random half. The node dials its targets,
  sends them heartbeats, and pulls replicated changes from them. A node also pulls from
  the nodes that chose it, less often, so a node that nobody chose still replicates.
  Every 60 seconds the node swaps one random target for another member. A target that
  becomes `suspect`, `dead`, or busy is replaced at the next tick. When no live node is left,
  a target that does not answer gives its place to the node with the fewest failed dials, so
  two nodes on one local network find each other also without the relay. A session to a node
  that leaves the view closes, unless a stream, a download, or a call used it within
  `idle_session_seconds`: then it becomes a call session and closes once idle.

| `NodeView.state` | Meaning |
|---|---|
| `self` | This node. |
| `connected` | This node has a session with it. |
| `alive` | No session, but its beat increased recently. |
| `suspect` | The beat stopped increasing. |
| `dead` | Silent for `dead_after_seconds`. |
| `incompatible` | No common peer protocol version, or none named; no connection. |

`NodeView` also has `node_id`, `application`, `permissions`, `labels`, `path` (`direct`,
`relay`, `local`, `unknown`), `rtt_ms`, `advertised`, `last_seen_at`, `protocol`,
`protocols`, `stackemic_version`, `application_version`, `replication_digest`, `view`
(`True` for view targets), and `release`.

| `release` | The peer |
| --- | --- |
| `newer`, `older` | Announces a higher or lower application version (PEP 440). |
| `same` | Same version and replication plan. |
| `collision` | Same version, other replication plan: one build did not bump it. |
| `unknown` | Anything else, such as a source checkout without a version. |
| `None` | This node. |

Give each build that changes a replicated table its own application version.

| Limit | Value |
| --- | --- |
| Inbound view sessions | `2 * view_size`; beyond it, the dialer gets a call session and retries after 120 s. |
| Pending connections | 2 per node ID (`MAX_PENDING_PER_NODE`), 64 in total (oldest evicted). |
| Requests before the hello | 16 KiB each, one at a time. |
| Per connection, after the hello | 32 requests and 64 open streams at once (a light session: `light_stream_budget`). |
| Known nodes | 1024. |
| Hello, join timeout | 5 s (`HELLO_TIMEOUT_SECONDS`), 15 s (`JOIN_TIMEOUT_SECONDS`). |
| Peer addresses | Relay `http(s)://` URL; direct `ip:port` or `[ipv6]:port`. |
| Peer outside the view | A call, stream, forward, job claim, or blob read opens a call session without heartbeat or replication. |

- **Member records.** Each node signs a record about itself: application, address,
  labels, advertised values, queued job counts, protocols, versions, replication digest, and
  certificate. Heartbeats carry the records that the receiver lacks, at most
  `members.MAX_GOSSIP_RECORDS` (64) per heartbeat. A record is accepted only when its signature and its certificate verify,
  the certificate names the same node, the node is not revoked, and the version is newer
  than the held one. The receiver stores the certificate of a record and uses it for the
  session when it verifies and was issued later. A session closes when the certificate of
  its peer expires.

Heartbeats carry signed beats, so liveness needs no session; a forged beat is ignored.

### Advertise values

Use advertised values for small, current facts, like free slots. Use a replicated table
for lasting data. Declare `advertised_keys=("slots_free",)`, then:

```python
await self.network.advertise("slots_free", 3)     # any JSON value
await self.network.advertise("slots_free", None)  # remove it
# on a peer: node.advertised == {"slots_free": 3}
```

| Rule | Result when broken |
| --- | --- |
| The key is declared, by one owner only | `NetworkConfigError` |
| The value is JSON | `ValueError` |
| All values fit in 16 KiB | `AdvertisementTooLargeError`; earlier values stay |

Values are pushed at once, at most every 0.25 s (`RECORD_PUSH_MIN_INTERVAL_SECONDS`).
Change a value at most once per heartbeat, and round it.

When a function gives the value, declare it with `advertise=`. The node calls it in a worker thread
once for each heartbeat, and publishes the value when it changes. A function that raises keeps its
last value, and Stackemic logs the first failure.

```python
Network(..., advertise={"models": lambda: sorted(loaded_models())})
```

Changes of a node record, state, or release are events on the `network.nodes` live topic,
keyed by node ID, with `state`, `version`, `application_version`, and `release`. The own
record also has `network_state` and `reason`.

## Light members

A light member is a call-only client, such as a browser page, a Node.js service, or a mobile
app. It holds a key and a certificate but runs no Stackemic application. The TypeScript
package `@lunisticai/stackemic` provides it: [Generated JavaScript and TypeScript clients](10-generated-clients.md).

```text
light member ── join.request (ticket, member "light") ──▶ admin
light member ◀─ certificate and full members ─────────── admin
light member ── network.hello, then network.call ──────▶ full member
light member ◀─ data ─────────────────────────────────── full member
light member ◀─ close 4001 "revoked" after a revocation ─ full member
```

| Point | Behaviour |
| --- | --- |
| Network data | None: no address book entry, gossip, or replication. |
| Operations | `network.call`, `network.members`, `network.renew`, `network.revocations`, and `stream` heads. Never `service` heads. Others get `peer_unauthorized`. |
| `network.members` | Full members that are connected or alive with an address, this node first, at most 1024. |
| Lifetime | The shortest among its roles; a role without `role_certificate_ttl_seconds` counts as `certificate_ttl_seconds`. |
| Renewal | From the admin when under a quarter of the lifetime is left, and when a full member refuses the certificate after a role change. After expiry, join again with a new invite. |
| Browser key | Raw, in IndexedDB; any script of the origin reads it. Revoke at logout, use short lifetimes: [Security](../09-operate/02-security.md). |
| Browser network | Relays only: [iroh](../08-adapters/08-iroh.md). |
| Browser relay | The admin names it, `Iroh(relays=("https://relay.example.com",))`, and the ticket carries it. `relaysOf(decodeTicket(ticket))` reads it and throws a `ProtocolError` without an `https` relay. |
| Mobile background | Connections drop. Open the member again from its store with `LightMember.open`, and open the streams again. |

A closed connection carries a QUIC close code and the text `"<code> <reason>"`:

| Code | Meaning | TypeScript error |
|---|---|---|
| 1000, 1001 | Normal end, shutdown | `PeerUnavailableError` |
| 1002 | Failed hello | `ProtocolError` |
| 1008 | Unauthorized, hello timeout | `PeerUnauthorizedError` |
| 1013, 4000 | Busy, idle | `PeerUnavailableError` |
| 4001 | Revoked | `PeerRevokedError` |
| 4002 | Certificate superseded | `CertificateSupersededError` |
| 4003 | Certificate expired | `CertificateExpiredError` |

### See the light members

A full member lists the light sessions that it holds now. The admin lists every light member that
it admitted:

```python
sessions = app.network.api.light_sessions()   # LightSessionView, on any full member
members = app.network.api.light_members()     # LightMemberView, on the admin only

# The admin creates an invite with display labels.
from stackemic.runtime.network import membership
ticket = membership.create_invite(app, roles=("device",), labels=("name.phone",))
```

The CLI does the same. Repeat `--label` for more labels:

```bash
stackemic network invite --app module:api --roles device --label name.phone
```

| Call | Fields of each view |
| --- | --- |
| `light_sessions()` | `node_id`, `application`, `permissions`, `labels`, `path`, `rtt_ms`, `connected_at`, `last_seen_at`, `expires_at` |
| `light_members()` | `node_id`, `application`, `roles`, `labels`, `issued_at`, `expires_at`, `revoked` |

- A light session is never in `nodes()`.
- `light_members()` lists online and offline members. It works without the running network. A
  member other than the admin gets a `MembershipError`.
- The joined member gets the labels of its invite and sends them in its hello. A device can send
  other labels (`LightMemberOptions.labels`). Labels are display text, never an access rule.
- `last_seen_at` is the last request or stream that this full member served. It does not replicate.
  For one value for the network, ask each full member and take the latest.
- The live topic `network.light_sessions` publishes `{"state": "open", "reason": null}`, then
  `{"state": "closed", "reason": ...}`, keyed by node ID. The reason is `ended`, `revoked`,
  `superseded`, or `expired`.

```mermaid
flowchart LR
    L[Light member] -->|hello with labels| A[Admin]
    L -->|hello with labels| B[Full member B]
    A -->|open and closed events| TA[(network.light_sessions)]
    B -->|open and closed events| TB[(network.light_sessions)]
    A -. light_members .-> M[Grants: every light member]
    A -->|revocation| B
    A -->|close 4001| L
    B -->|close 4001| L
```

A revocation closes the light sessions on every full member. The interoperability test measured
163 ms on the admin and 57 ms on a second full member.

### Stream budget

`Network.light_stream_budget` (default 64, from 1 to 96) limits the open route streams of one light
session.

| Streams of one connection | Count |
|---|---|
| Bidirectional streams that the connection allows | 128 |
| Requests at once (`network.call`, `network.renew`, ...) | 32 |
| Open route streams of a light session (`light_stream_budget`) | at most 96 |

A stream over the budget is refused at once with `stream_limit` (429). It never waits. The maximum
is 96, so that requests and route streams fit in the connection.

- The TypeScript client raises `PeerStreamLimitError`, which is retryable. Open the stream again
  after another one closes.
- Stackemic does not tunnel a code server. A tunnel that you build uses one stream for each TCP
  connection.

One page of code-server 4.151.0 with one terminal holds at most 5 to 6 connections at once, 2 of
them WebSockets, and moves 11 MB. The page loads below fetch its 30 files (35 MB without
compression) through a test tunnel route.

| Measure | Chromium | Android 16 WebView | Chromium, relay limited to 1 MiB/s |
| --- | --- | --- | --- |
| Call round trip, median | 4.6 ms | 32.6 ms | 2.5 ms |
| Call round trip, 95th percentile | 11.5 ms | 54.6 ms | 5.7 ms |
| Throughput of one stream | 4.2 MiB/s | 5.5 MiB/s | 1 MiB/s |
| Page files, 1 stream | 6.0 s | 7.4 s | 34.1 s |
| Page files, 4 streams | 5.4 s | 5.6 s | 34.9 s |
| Page files, 20 streams | 5.2 s | 4.8 s | 34.2 s |

The member, the relay, and the client ran on one busy machine. The numbers show the cost of the
protocol and the engine, not of a real network. More than 4 streams did not load the page much
faster. A relay byte limit sets the load time for every stream count.

## Test endpoints without Iroh

`LocalTransport` is an in-process transport, so a test needs no relay. The node stays
`not_joined`: local endpoints work, and peer work raises `MembershipError`. Save this next
to `app.py`:

```python title="test_app.py"
from app import Readings
from stackemic import Network, Stackemic
from stackemic.access import Access
from stackemic.databases import SQLite
from stackemic.mesh import LocalNetwork, LocalTransport
from stackemic.tooling.testing.helpers import LifespanTestClient

network = Network(transport=LocalTransport(LocalNetwork()), roles=("runner",), key_dir="test-keys")
api = Stackemic("fleet", stacks=[Readings], database=SQLite("test.db"), mode="dev",
                access=Access(permissions=("runner",)), network=network)

with LifespanTestClient(api) as client:
    print(client.post("/readings/add", json={"celsius": 1}).json())
    print(client.get("/readings/nodes").json()["detail"]["message"].split(". ")[0])
```

```text
{'saved_on': 'admin'}
nodes() needs network membership
```

`LocalNetwork.partition(a, b)` and `heal()` cut and restore the link between two nodes of
one `LocalNetwork`. To test peer calls, use two processes and a local relay, as above.

## Timers that stay

Nothing polls for a change. These timers remain, for events that send no notice:



| Timer | Why | Live feed |
| --- | --- | --- |
| Heartbeat | A stopped node sends nothing. | `network.nodes` |
| Replication repair round | A change notice can be lost. | `tables.*` |
| Quarantine retry | It waits for its time. | `network.replication`, `tables.*` |
| Certificate renewal, lease expiry, blob cleanup | They end on a date. | None |
| Remote job retry after an error | It waits for its time. | `jobs` |
| Queued job counts and revocation list, per heartbeat | Another process, such as the CLI, can send no notice. | `jobs`, `network.nodes` |



## Limits

| Limit | Detail |
| --- | --- |
| Size | 250 nodes. Each data node holds every replicated row and network vector: size it for all of them. |
| Not replicated | Job tables, except `_stackemic_job_schedules`. Vector indexes are built by each node. |
| Not offered | Consensus, a global scheduler, distributed transactions, sealed values (serve secrets from an exposed endpoint). |
| Liveness | A member can relay the last signed beat of a node that stopped. |
| Blob fetch | If every peer of the chosen piece list lies, one full download is lost and retried without them. |
| Service forwarding | Raw TCP to loopback only. |

A network runs one peer protocol version. A release that adds a version removes the oldest one.

## Errors

All are in `stackemic.mesh` and subclass `NetworkError` (`network_error`), so one `except`
catches them.

| Error | Code |
|---|---|
| `NetworkConfigError` | `network_config_invalid` |
| `AdvertisementTooLargeError` | `advertisement_too_large` |
| `NetworkNotRunningError` | `network_not_running` |
| `NetworkTransactionError` | `network_transaction_open` |
| `MembershipError` | `membership_invalid` |
| `PeerRevokedError` | `peer_revoked` |
| `CertificateSupersededError` | `certificate_superseded` |
| `PeerUnauthorizedError` | `peer_unauthorized` |
| `PeerUnavailableError` | `peer_unavailable` |
| `ProtocolError` | `protocol_invalid` |
| `PeerCallError` | the remote code |
| `PeerStreamClosed` | `peer_stream_closed` |
| `OwnerUnknownError` | `replica_owner_unknown` |
| `NotOwnerError` | `replica_not_owner` |
| `ReplicationWriteForbidden` | `replica_write_forbidden` |
| `ClockDriftError` | `clock_drift` |
| `BlobNotFoundError` | `blob_not_found` |
| `BlobIntegrityError` | `blob_integrity_failed` |
| `BlobTooLargeError` | `blob_too_large` |

## Next steps

- [Operate a Node Network](../09-operate/10-node-network.md) to run relays and operate the nodes.
- [Network tasks and leases](17-network-tasks-and-leases.md) to run one task on one node.
