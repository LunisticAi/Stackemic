# `stackemic.runtime.network`

Runtime owner of the peer-to-peer node network.

## Scopes
Each item that can go to peers has one network scope: `"local"`, or the network form of the item. `runtime/boot/app/network_scopes.py::bind_network_scopes` resolves the scopes once, on `ConfigGraph`, with the rule call value > `Network(scopes=)` > item declaration (`network=`, `__network__`) > `Network(scope=)` > `"local"`. The replication plan, the vector backend (`vectors.py`), and the file sync (`files_sync.py`) read the resolved scopes from the graph.

## Leases
One lease primitive decides every network task. `leases.py` serves the three admin operations `leases.acquire`, `leases.renew`, and `leases.release`; only the node in `admin.id` registers them, and `call_authority` sends them to that node. `runtime/leases/authority.py::LeaseAuthority` holds the only lease rules, on the replicated table `_stackemic_leases` (`TableLeaseStore`, owner policy, accepted only from the admin origin).
- A lease has a name, a holder, a `ttl_seconds`, and a fencing token. The token is an integer per name. It only increases, and it survives a restart of the authority.
- The holder counts its deadline from the time it sends the request. The authority counts from the time it receives the request. Another node can take the lease only after the authority deadline plus `lease_grace_seconds`.
- A renewal gets no grace. A release allows an immediate acquire and keeps the token. `force_release` raises the token; the old holder runs until its own deadline.
- After a restart of the authority, a held lease counts as held for its full ttl from the start of the authority.
- Both clocks are `NetworkRuntime.lease_clock` (`runtime/leases/clock.py::boot_clock`), which keeps counting while the machine sleeps.
- When the admin cannot be reached, nobody acquires or renews, and holders stop at their own deadline. A tenant node cannot hold a lease.
- Never decide a network task from member records, permissions, or heartbeats.

## Modules
- `runtime.py`: `NetworkRuntime`, the node for one application: startup, shutdown, renewal and expiry loops, handlers for peer calls and job dispatch.
- `peers.py`: `PeerManager`: endpoint, accept and dial loops, hello, heartbeats, address book, `NodeView`, one connection per node.
- `members.py`: `MemberRecord`, signed gossip records (sign, wire form, `verify_record`) that carry what a node says about itself.
- `rpc.py`: operation registry, per-stream server dispatch and stream budget, client `request`, peer endpoint execution (`PeerPrincipal`).
- `streams.py`: `PeerStreamService` (server side of route streams) and `open_route_stream` (client side).
- `peer_websocket.py`: `PeerWebSocketTransport`, the WebSocket surface over a peer stream.
- `forwarding.py`: `ServiceGateway` (server side of service streams) and `PeerForward` (local listener that tunnels to a service).
- `owners.py`: `owner_of`, the owner node of a row of an `owner` table.
- `leases.py`: `register_authority` (on the admin: `NetworkRuntime.lease_authority` and the lease operations) and `call_authority`.
- `membership.py`: `init_network`, invites, join, grants, role changes, renewal, and revocation.
- `dispatch.py`: `DispatchStore` (origin-side routed jobs) and `DispatchClient` (runner-side offers, claim by ID, admission, report, and renew).
- `api.py`: `NetworkAPI`, returned by `self.network`, and `BlobAPI`, returned by `self.network.blobs`; both read the current tenant and delegate.
- `capacity.py`: `CapacityLedger` (the reservations of this node and what is free beside them), `read_machine`, and `CapacityMonitor`.
- `cards.py`: the readers of the graphics cards, one for each vendor.
- `node_state.py`: `seed_network_state` writes the state row of this node when the row is absent. Startup calls it in both modes. The row is node data, not schema.
- The node network tables belong to the `node_network` Alembic branch (revisions `mesh_0001`, `mesh_0002`, `mesh_0003`, `mesh_0004`, `mesh_0005`, and `mesh_0006`, in `stackemic.databases.migrations`). The branch is always in `version_locations`, so `alembic upgrade heads` and `stackemic migrate upgrade` create and upgrade the tables for every application. Bootstrap startup does the same in development.
- `blobs/`: `store.py` (`BlobStore`: private blob directory, temporary and partial files, read-only objects, `_stackemic_blobs` records, holder index, pins, visibility and grant rules), `service.py` (`BlobService`: per-blob locks, `put`, `fetch` with resume and verification, the `blob.read` handler, and `collect_garbage`), and `collections.py` (`put_tree`, `fetch_tree`, `read_collection`).
- `replication/`: `plan.py` (tables from the graph scopes, plan digest), `capture.py` (local writes, SQL guards), `signing.py` (origin signatures), `apply.py` (remote changes), `quarantine.py` (waiting changes: backoff, caps, age), `cursors.py` (read position per peer), `sync.py` (pull handler and loop, digest, compaction).

## Capacity and placement
A runner with `Network(capacity=...)` decides for each offer with its routing strategy (`dispatch.py`), then asks the admission of the application, then reserves the demand in the ledger. A reservation lasts until the execution ends. The published values are in the member record; a wrong or old value costs at most one wait.

## Design rule
Verify-mode startup only reads the network schema and fails with `schema_not_ready` unless the `node_network` branch is at head. The first startup of a node seeds its state row, and later startups only read it. Pure contracts live in `stackemic.mesh`; this package may import them but they never import it. The admin is the node in `admin.id`; no decision reads gossiped permissions. Every replicated change is signed by its origin and needs the certificate of that origin. Capture refuses a change larger than `max_message_bytes` less `ANSWER_RESERVE_BYTES`, so a pull answer can always carry it. Revocation acts on sessions only, never on apply. Execution leases never cross nodes: a routed job runs under the local job runtime and the origin only tracks a claim by generation. A blob record never grants a wider tenant scope than the record that granted it on its source. Blob file work and blob record writes run in threads; blob record reads run on the event loop thread. Blob writes never run inside an open request write transaction. Every stream starts with one head frame; a request body is read only inside a request slot. Route and service streams have their own budget per connection. Remote job claims go through `jobs.offer` and `jobs.claim`; every admitted claim is released once.
