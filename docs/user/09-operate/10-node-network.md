# Operate a node network

Run a node network ([Node Network](../06-capabilities/15-node-network.md)) in
production: create it, add and revoke nodes, back up its keys and data, and
upgrade it. Every command below is `stackemic network ... --app module:attribute`.

## Create a network and add a node

One file serves both nodes: `FLEET_NODE` picks the database and its key
directory. The packages to install are in [Node Network](../06-capabilities/15-node-network.md).

```python title="app.py"
import os

from stackemic import GET, BaseModel, Network, Stack, Stackemic
from stackemic.access import Access
from stackemic.adapters.iroh import Iroh
from stackemic.databases import SQLite

NODE = os.environ.get("FLEET_NODE", "admin")  # one database for each node

class Note(Stack(BaseModel)):
    __tablename__ = "notes"
    title: str

    @GET("peers", auth=False)
    def peers(self):
        return [[n.permissions, n.state] for n in self.network.nodes()]

api = Stackemic(
    "fleet",
    stacks=[Note],
    database=SQLite(f"{NODE}.db"),
    mode="dev",
    access=Access(permissions=("runner", "client")),
    network=Network(
        # A local test relay. In production: two https:// relay URLs.
        transport=Iroh(relays=("http://127.0.0.1:3340",), allow_insecure_relays=True),
        roles=("admin",) if NODE == "admin" else ("runner",),
    ),
)
```

The admin node signs the certificates. It must be running when a node joins.

```bash
docker run -d --rm -p 127.0.0.1:3340:3340 n0computer/iroh-relay --dev

stackemic network init --app app:api                    # admin
stackemic run app:api --port 8711 &                    # wait for startup
TICKET=$(stackemic network invite --app app:api --roles runner)

FLEET_NODE=worker stackemic network join --app app:api "$TICKET"
FLEET_NODE=worker stackemic run app:api --port 8712 &
```

`init` prints `network` and `node`. `join` prints:

```json
{
  "expires_at": 1800632573.14,
  "network": "51a0d56280f6e64fffa9746648815f611565084641ddd799155a4570b2b19659",
  "node": "f061f47815903b988c9e1d5c36ef32ff2c9e7a28707ad704f7216a37cd8d795b",
  "permissions": [
    "runner"
  ]
}
```

A few seconds later, the admin sees the worker:

```bash
curl -s localhost:8711/notes/peers
```

```json
[[["admin"],"self"],[["runner"],"connected"]]
```

| Command | Option | Default | Effect |
| --- | --- | --- | --- |
| `init` | | | Creates `network.key`, `network.pub`, `admin.id`, and the admin certificate. Needs `admin` in `Network(roles=...)`. |
| `invite` | `--roles a,b` | required | Role or permission names of the node. The admin keeps them as its grant. |
| `invite` | `--ttl SECONDS` | `invite_ttl_seconds` (900) | Lifetime of the ticket. A ticket works once. |
| `invite` | `--application NAME` | this application | The application that the ticket admits. |
| `invite` | `--tenant T` | none | Binds the node to a tenant. |
| `join` | `TICKET` | required | Stores the certificate. Restart a node that is already serving. |

A node that runs routed jobs ([Durable Jobs](../06-capabilities/05-durable-jobs.md))
also needs `jobs=JobsConfig()`, `queues`, `job_permissions` (whose jobs it runs), and
`claim_permissions` (who may claim its jobs):

```python
Network(..., queues=("default",), job_permissions=("client",), claim_permissions=("runner",))
```

## Run two relays

Nodes connect directly, or through a relay when they cannot. Run
the upstream `iroh-relay` on two hosts: one relay is a single point of failure
for nodes behind strict NAT.

```text
 node A ◀──────── direct (when NAT allows) ────────▶ node B
    │                                                  │
    ├──────────────▶  relay-1.example.com  ◀───────────┤
    └──────────────▶  relay-2.example.com  ◀───────────┘
```

Each relay host needs a public IP address, a DNS name, a TLS certificate
(`iroh-relay` can get one through ACME), and a `relay.toml`:

```bash
docker run -d --name iroh-relay --restart unless-stopped \
  -p 80:80 -p 443:443 -p 7842:7842/udp \
  -v "$PWD/relay.toml:/config/relay.toml:ro" \
  n0computer/iroh-relay --config-path /config/relay.toml
```

List both URLs in `Iroh(relays=(...))` on every node.

### Relay limits

`iroh-relay` 1.2.0 has no byte limit by default. These options of `relay.toml` set one:

```toml
[limits.client.rx]
bytes_per_second = 10485760   # bytes that one client sends to the relay
max_burst_bytes = 20971520
```

```mermaid
flowchart LR
    Member["Full member<br/>one client of the relay"] -- "one byte limit" --> Relay
    Relay --> Phone
    Relay --> Browser
```

The limit counts what one client sends. A full member is one client of its relay. All devices
that read from it through the relay share its limit, so set the limit for the sum of their
traffic. The measured effect is in [Node Network](../06-capabilities/15-node-network.md).

`relay.toml` also accepts `accept_conn_limit` and `accept_conn_burst`, but version 1.2.0 does not
apply them. Limit new connections in front of the relay.

## Check the state of a node

```bash
stackemic network members --app app:api \
  | jq -c '.[] | {permissions, granted, path, release, revoked}'
stackemic network status --app app:api \
  | jq -c '{state, reason, permissions, membership: .membership.state}'
```

```json
{"permissions":["admin"],"granted":null,"path":null,"release":null,"revoked":false}
{"permissions":["runner"],"granted":["runner"],"path":"direct","release":"same","revoked":false}
{"state":"joined","reason":null,"permissions":["admin"],"membership":"member"}
```

| Command | Prints (JSON) |
| --- | --- |
| `members` | Known nodes, this one included: address, permissions, path, round trip, versions, `release` ([Node Network](../06-capabilities/15-node-network.md)), `revoked`, `self`. On the admin, also `granted` and `pending`. |
| `status` | `node`, `state`, `reason`, `network`, `permissions`, `certificate_expires_at`, `membership`, `nodes`, `quarantine`, and `configured_permissions` when it differs. |
| `leases --prefix P` | Leases ([Network tasks and leases](../06-capabilities/17-network-tasks-and-leases.md)) that this node knows: holder, token, metadata. |
| `release-lease NAME` | Admin only. Frees the lease and raises its token. The old holder learns it at its next renewal. |

These commands read stored state, not who is connected at this moment.

Without a usable membership, a node still serves local endpoints, writes, jobs,
and blobs, but network calls fail. `status`, readiness, and the `network.nodes` live
topic report the state:



| `state` | When | Do this |
| --- | --- | --- |
| `joined` | The certificate verifies. | Nothing. |
| `not_joined` | The key directory has no membership file. The node is ready. | `stackemic network join --app ... <ticket>`, then restart. |
| `membership_invalid` | A membership file is missing, damaged, or not private, or the certificate is for another version, node, or network, expired, from the future, or revoked. | On the admin: `stackemic network init --app ...`. Elsewhere: join with a new ticket. Then restart. |



```json
{"state": "membership_invalid", "reason": "file is not private: private file mode is not permitted"}
```

On the admin, `init` then signs a new admin certificate and prints
`"resigned": true`. The network ID and the other certificates stay valid. `join` and this `init` copy the files that
they replace to `membership-backups/`. After a change of certificate version (4),
run `init` on the admin, then invite and join every other node.

## Read live network state from a served endpoint

The network runs only in the runtime service, not in a CLI worker. An endpoint that reads
connected peers, calls a peer, or reads a blob must run there.



| You call the endpoint from | What you do |
| --- | --- |
| HTTP | Nothing. The runtime service runs it. |
| MCP, also through the installed `<app>-mcp` command | Nothing. The bridge calls the runtime service. |
| The installed CLI | Set `run_in="service"` in `cli.py`. |



This `cli.py` runs the endpoint of every command in the runtime service:

```python title="cli.py"
from app import api

cli = api.typer.application(run_in="service")
```

See [Typer](../08-adapters/04-typer.md), section "Choose the process of a command".
Check `self.network.running` in code that also runs in a CLI worker. What works in a CLI worker
is listed in [Node Network](../06-capabilities/15-node-network.md).

## Change the roles of a member

The admin changes the grant of a member, and the node keeps running:

```bash
stackemic network grant --app app:api <node-id> --roles client \
  | jq -c '{roles, permissions, running_node_notified}'
stackemic network members --app app:api \
  | jq -c 'map(select(.self|not))[] | {permissions, granted, pending}'
```



| Option | Effect on the stored grant | Refused |
| --- | --- | --- |
| `--add NAMES` | Adds the names. | A name that the access model does not declare. |
| `--remove NAMES` | Removes the names, also undeclared names. | A name that the grant does not hold, or a permission that a role of the grant still gives. |
| `--add` and `--remove` together | Does both in one transaction. | The same name in both. |
| `--roles NAMES` | Replaces the grant. | A name that the access model does not declare. `--add` or `--remove` with it. |



The command also refuses a grant that would give no permission. A refused command writes nothing.
With `--add` and `--remove`, a change that leaves the grant as it is prints `"changed": false`,
and the certificate of the member stays valid.

With `members` before and after the renewal:

```json
{"roles":["client"],"permissions":["client"],"running_node_notified":false}
{"permissions":["runner"],"granted":["client"],"pending":true}
{"permissions":["client"],"granted":["client"],"pending":false}
```

```text
grant ─▶ cut-off ─▶ old certificate refused ─▶ renewal ─▶ new permissions
```

| Case | Result |
| --- | --- |
| Member online, or back online | It renews with the admin, usually within seconds. |
| `pending` stays `true` | Invite it again with `--roles`, `join`, and restart it. A restart alone can leave it pending. |
| A peer is offline or cut off | It keeps the old permissions until it reads the cut-off (at latest in the next repair round, `sync_interval_seconds`) or the certificate expires. |
| `access` changes what a granted role holds | `pending` is `true` until the next renewal. |
| `access` does not declare a name of the grant | `members` lists it in `undeclared`. Declare it again, or use `--remove`. |
| A granted permission requires a permission that the grant does not give | `members` lists it in `withheld`, with the missing permissions. Grant those too, or use `--remove`. |
| Admin node, revoked node, or a node that did not join this admin | Refused. |

In Python: `membership.grant_roles(app, node_id, add=("reports",))` from
`stackemic.runtime.network`. It also takes `remove=` or `roles`.

### What a renewal gives

At each renewal, the admin issues the permissions that the stored grant gives in the access
model of the application now:



| The stored grant names | The new certificate |
| --- | --- |
| A role or permission that the access model declares | Holds its permissions. |
| A name that the access model does not declare | Does not hold it. |
| A permission whose required permission is missing | Does not hold it. |
| No name that gives a permission | Is not issued. The renewal fails, and the message names the ignored names. |



The stored grant does not change. When the application declares the name again, the next renewal
gives the permission back. With the default times, that can take up to 23 days. To renew at once,
run `stackemic network grant --roles` with the names of the grant. The admin logs one warning when
the ignored names of a member change. To clean the grant, use `stackemic network grant --remove`.

## Revoke a node

Only the admin can revoke. No restart is necessary.

```bash
stackemic network revoke --app app:api <node-id> --reason "lost laptop"
```

A new join of that node fails:

```json
{"error": {"code": "membership_invalid", "message": "node 31dee1f865cd90bc8e9eb9dbcbb65a2e61f5bc1235563bf6d4e7bab1959369cd is revoked by the network admin (revocation a4a683ed-e507-4727-b1b7-227c0c2d6219 at 1798040487: lost laptop)"}}
```

`running_node_notified` tells when the admin applies the revocation:

| Value | The admin node | Active |
| --- | --- | --- |
| `true` | Runs in the runtime service. | At once. |
| `false` | Runs in an ASGI server, such as `stackemic run` or `uvicorn`. | Within two heartbeats (4 s by default). |
| `false` | Does not run. | At its next start. |

Each member that receives the revocation closes its connection to the revoked
node. Peers refuse its hello and renewal with `peer_revoked`. `join` fails as shown above.

In the serving process of the revoked node, `self.network.membership` holds
`state="revoked"`, `refused_by`, and `reason`, and its peers show as `dead`. Its
`status` command can still print `member`: it reads only the stored revocation list.

The ID is 64 lowercase hexadecimal characters. An ID that the admin never met
(address book, certificates, used invites) is refused, so a typo cannot leave the
real node active. `--force` revokes it anyway.

## Leave a network

Stop the node, then remove its membership:

```bash
stackemic network leave --app app:api
```

The node keeps its node key, its node ID, and its local rows and files. The command prints the
node ID in `node`, so that the admin can revoke it. A revoked node ID cannot join the same
network again.

A node sends every shared row, file, and vector to the network that it joins. It also still runs
the jobs that it claimed from other nodes. So the command refuses while the node holds shared
data, and names what it found:



| Situation | What you do | Result |
| --- | --- | --- |
| The node holds no shared data | `network leave` | The node starts as `not_joined` and can join a network. |
| You need the data in the next network, or you are not sure | Keep this node. Give a new node a new database. | Nothing is deleted. |
| You do not need the data on this node | `network leave --discard-data` | A database backup, then shared rows, shared files, vectors, blobs, routed jobs, and the jobs of other nodes are deleted from this node. |



The other members keep the rows that they received from the node. `--discard-data` writes the
backup to `<database file>.backups/` and prints its path in `database_backup`. The backup does
not hold files and blobs: copy them first if you need them. The removed membership files go to
`membership-backups/` in the key directory.

The command refuses these nodes, and then nothing changes:

- The admin node, because the members cannot renew without its network key.
- A node that has not joined a network.
- A node whose runtime service runs, or whose database another process holds. A node that you
  serve with another ASGI server, such as `uvicorn`, holds no such lock: stop it first.
- With `--discard-data`, a node with local rows that refer to shared rows by a foreign key. The
  message names the tables. Delete those rows first.

In Python: `await membership.leave(app, discard_data=False)` from `stackemic.runtime.network`.

## Change the roles of the admin node

Change `Network(roles=...)` on the admin, then run:

```bash
stackemic network roles --app app:api | jq -c '{permissions, changed}'
```

```json
{"permissions":["admin"],"changed":false}
```



| Case | Result |
| --- | --- |
| New roles that keep `admin` | New admin certificate with the same network key, application, and tenant. `changed` is `true`. |
| Same permissions | No new certificate. `changed` is `false`. |
| Roles without `admin`, or a node that is not the admin | `membership_invalid`. No file changes. |



Peers use the new permissions from the next heartbeat, or from the next start of
a stopped node. In Python: `membership.set_roles(app)`.

## Protect the keys

The key directory is `<database file>.network/` unless `Network(key_dir=...)`
sets it. It must be private (mode `0700`).

```text
admin.db.network/
├── node.key           # this node's key, created on first use
├── network.key        # signs certificates. Admin only
├── network.pub        # the network public key
├── admin.id           # node ID of the admin. Membership needs it
└── certificate.json   # this node's certificate
```

Back up `network.key` offline. Whoever holds it can add nodes. It cannot be
rotated: if it is lost, create a new network.

You can create the node ID before the application enables `network=`. These
commands need no `--app`:

```bash
stackemic network key create --key-dir keys1          # keeps an existing key
stackemic network key show   --key-dir keys1
stackemic network key import --key-dir keys2 exported.key   # private, 32 bytes
```

Each prints `{"node": "<node id>"}`. `import` refuses a directory that holds a
different key. In Python: `create_node_key`, `import_node_key`, and
`read_node_id` from `stackemic.mesh`.

## Manage the blob directory

Blobs live in `<database file>.blobs/` unless `Network(blob_dir=...)` sets another place.
The node creates it at start with mode `0700`, also when it has not joined a network.

| Path | Content |
| --- | --- |
| `objects/<2 hex>/<sha256>` | Verified, read-only blobs. |
| `partial/<sha256>` | A fetch in progress. A later fetch resumes it. Removed at start after 7 days. |
| `tmp/` | A `put` in progress. Emptied at start. |

Back it up with the database, because `_stackemic_blobs` names these files. A
record without its file is not visible, and the next fetch downloads it again.

Without `blob_store_max_bytes`, watch the disk. With it, every 10 minutes
(`blob_gc_interval_seconds`) the node deletes the oldest unpinned blobs that another node can serve to the same tenants.
`self.network.blobs.pin(sha256)` keeps one.

A crash during `fetch_tree` can leave `.<name>.staging-<id>` next to the
destination. You can delete it.

## Back up and reset node data

The network keeps 17 tables in the application database (the `node_network`
branch of the framework revisions). Read their names from the code:

```python
from stackemic.mesh import network_schema_tables

NETWORK_TABLES = frozenset(table.name for table in network_schema_tables())
```

| Content | Tables (prefix `_stackemic_`) |
| --- | --- |
| Membership | `network_state`, `network_nodes`, `network_certificates`, `network_invites`, `network_revocations`, `network_grants` |
| Replication | `changes`, `replica_rows`, `replica_columns`, `replica_quarantine`, `replica_cursors` |
| Files and data | `blobs`, `blob_holders`, `files`, `vectors` |
| Jobs and leases | `job_dispatch`, `leases` |

- Back up with `create_backup(database, destination)` from
  `stackemic.databases.backups` (online copy, integrity check, SHA-256).
  `stackemic migrate upgrade` also backs up before it changes a database.
- Restore the database, the key directory, and the blob directory together.
- A reset of application data must keep all 17 tables.
- Do not drop the network tables to change the network of a node. The node then records every
  shared row of its database as its own and sends it to the next network. Use
  [`stackemic network leave`](#leave-a-network).
- Invites, grants, and revocations exist only on the admin. Restore the admin
  from a backup: a reset forgets every revoked node.

A missing table is not repaired: startup fails with
`sqlite3.OperationalError: no such table: ...`, or the node starts and fails when
it uses the table. Restore the database from its backup.

In verify mode, run `stackemic migrate upgrade`; a branch that is not at head
fails with `schema_not_ready`.

## Upgrade the nodes

Deploy a versioned artifact (a wheel from `stackemic tool install .` or your
index, or a container image), not `git pull`. Upgrade one node at a time with
`upgrade_candidate_application()` (see
schema lifecycle ([Schema Lifecycle](05-schema-lifecycle.md))).

```text
runners and peer-call targets ──▶ then the nodes that call them
```

Your application owns compatibility between its versions. Add endpoints, job
operations, payload fields, and columns first. Use them when every node has them.
Remove the old ones one release later.

- Give each build that changes a replicated table its own application version.
- The peer protocol is 10. A node without it is `incompatible` until upgraded.
- `stackemic migrate upgrade` applies the network revision `mesh_0006`. The admin renews only a
  node that it has a grant for, and a node gets its grant when it joins.
- Nodes on different releases still connect. A refused peer call names both versions.
- A runner gets only the jobs whose operation it mounts.

| Watch | Meaning |
| --- | --- |
| `release` in `status.nodes` | `newer`, `older`, `collision`: see [Node Network](../06-capabilities/15-node-network.md). |
| `upgrade_required` on the `network.replication` topic | A peer runs a newer release. Use it to update this node. |
| `peer_outdated` on the same topic | A peer runs an older release. |
| A log warning, once for each peer | Other Stackemic version, application version, or replication plan. |



| A replicated change of | At a node that runs | Result |
| --- | --- | --- |
| A newer schema | An earlier release | Waits in quarantine until this node is upgraded. |
| An earlier schema, origin still on it | A newer release | Waits until its origin is upgraded. |
| An earlier schema, origin now upgraded | A newer release | Dropped. The origin records the rows again at start. |



## Inspect and clear the quarantine

A change that cannot apply blocks later changes of its origin and row
(`blocked`). `status` counts them by origin and reason.

```bash
stackemic network quarantine list --app app:api --origin <node-id> --reason schema_mismatch
stackemic network quarantine discard --app app:api --all
```

```json
{"discarded": 0}
```

| Option | Selects |
| --- | --- |
| `--origin` | The node that wrote the change. |
| `--table` | The replicated table. |
| `--reason` | For example `schema_mismatch`, `awaiting_insert`, `blocked`. |
| `--fingerprint` | The schema fingerprint of the change. |
| `--limit` | `list` only: most changes to print (default 100). |
| `--all` | `discard` only: every waiting change, when no other option is given. |

After a `discard`, the changes behind apply at once. Discard only a change that can never apply.

## Fix repeated warnings

### Rows recorded again

```text
recorded 3 rows of workspaces again: their committed state had no change record
(a write did not go through replication capture)
```

Peers get the rows with their next pull. Find the write outside an ORM session
(raw DBAPI cursor, second engine, another process) or the manual edit of
`_stackemic_changes`. A repeat means the cause is still active.

### Slow links

```text
replication pull from <node-id> failed (...); next try in 10.3 s
```

After a pull that times out, the node asks that peer for half as much (never
below 64 KiB) and waits, longer after each failure, up to 30 s. If it repeats
for one peer, raise `rpc_timeout_seconds` or lower `max_message_bytes`.

Four pulls run at once, and live tables apply first.

### Calls that time out while the node is up

A connection runs 32 requests at once. When requests do not end, the next requests of that peer
wait, and the peer reports `PeerUnavailableError` ("did not answer ... in time"). After a wait of
5 seconds, the node that serves the requests logs one warning:

```text
all 32 request slots of the connection to <node-id> are in use: a request has waited 5 s
```

```mermaid
flowchart LR
  A[Calls of one peer] --> B{A free slot?}
  B -- yes --> C[The route runs]
  B -- no --> D[The request waits]
  D -- after 5 s --> E[Warning in the node log]
  D -- after the time limit of the peer --> F[PeerUnavailableError at the peer]
```

Find the exposed route that does not end, and give it a shorter `resilience.timeout_seconds`
([Route Resilience](../06-capabilities/08-route-resilience.md)). No warning means that a slot was free:
look at the peer and at the link.

## Set operating limits

Fields of `Network(...)`. The
capability page ([Node Network](../06-capabilities/15-node-network.md)) lists all.

| Field | Default | Effect |
| --- | --- | --- |
| `certificate_ttl_seconds` | 30 days | Certificate lifetime. |
| `role_certificate_ttl_seconds` | `{}` | Lifetime for each role. The shortest of a node's names wins. Each must exceed `renew_before_seconds`. |
| `renew_before_seconds` | 7 days | Renewal with the admin starts this long before expiry. |
| `rpc_timeout_seconds` | `30.0` | Timeout of one peer request. |
| `max_message_bytes` | 4 MiB | Largest peer message. Same value on every node. |
| `max_clock_drift_seconds` | `300.0` | Accepted clock skew. |
| `blob_store_max_bytes` | `None` | Blob quota. `None`: no collection. |

Keep clocks synchronized. Changes of a peer whose clock is further ahead than
`max_clock_drift_seconds` are quarantined, and certificates from the future are
refused.

## Limits and failures

A failed command prints `{"error": {"code", "message"}}` to standard error and
exits with status 2.



| You see | Why | Do this |
| --- | --- | --- |
| `Node has not joined a network; run stackemic network join` | No membership. | Join, then restart. |
| `This node is not the network admin.` | `invite`, `revoke`, `grant`, or `roles` on a member. | Run it on the admin. |
| `invite is invalid, used, or expired.` | A ticket works once. | Create a new ticket. |
| `peer_unavailable` on `join` | The admin is not running, or no relay is reachable. | Start the admin; check the relay URLs. |
| `... is revoked by the network admin` | The node ID is revoked. | It cannot join with this key. |
| `quarantine_selection_required` | `discard` has no selection. | Name one, or pass `--all`. |
| `certificate has expired` | Offline longer than the certificate lifetime. | Join with a new ticket. |



## Next

[iroh](../08-adapters/08-iroh.md) has the transport options.
