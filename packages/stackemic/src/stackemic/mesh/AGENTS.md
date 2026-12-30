<!-- docsdoc:codebase-links:start -->
## DocsDoc codebase guidance

Read a file below only when your task needs its guidance.

- `.docsdoc/codebase/user/06-capabilities/15-node-network.md`
<!-- docsdoc:codebase-links:end -->

<notes.node-network-agent-notes.root>

# Agent notes for the node network

Every message is one frame: `struct.pack(">BI", kind, length) + payload`. `FRAME_HEAD` (0, canonical JSON, at most `MAX_HEAD_BYTES` = 16 KiB), `FRAME_TEXT` (1), `FRAME_BYTES` (2), and `FRAME_CLOSE` (3, `{"code", "reason"}`, at most `MAX_CLOSE_BYTES` = 1 KiB). The codec is `stackemic.mesh.framing`.

One `FRAME_HEAD` starts every stream. The head kinds are `request`, `stream` (a route), and `service`. A stream answer is one `FRAME_HEAD` with `ok` true or an `error`. The ALPNs `stackemic/peer/2` and `stackemic/join/2` name envelope version 2, which never changes.

The hello negotiates the message protocol version: the highest version in both `PEER_PROTOCOLS`. `PEER_PROTOCOLS` is `(10,)`. Protocol 10 carries the `revision` of a routed job in `jobs.offer` (in each offer and in the `[dispatch_id, revision]` pairs of `skip`) and in `jobs.claim`, version 4 certificates (integer millisecond times, ASCII text), the member kind `full` or `light` in `network.hello` and `join.request`, and the close text `"<code> <reason>"`. Certificates hold permissions. Protocol 7 adds the lane and the transaction ID of `repl.pull` and the notice `repl.nudge` to protocol 6, which carries member records and beats in `network.heartbeat`, `purpose` (`view` or `call`) in `network.hello`, the operation `network.view`, `headers` in the body of `network.call` (the request headers that the plugins name in `forwarded_headers`), the operations `blob.pieces`, `jobs.status`, and `jobs.cancel`, and the `result` of `jobs.report`.

A beat on the wire is `[beat, version, signature]`. The signature is the node signature of the beat, which `verify_beat` checks against the node ID before a beat advances a stored beat. `network.heartbeat` ignores an unsigned or forged beat.

A later protocol change adds its number to `PEER_PROTOCOLS` and branches on `PeerSession.protocol` where the messages differ.

## Light members

- `PeerSession.light` marks a call-only session. `rpc.LIGHT_OPERATIONS` is `network.call`, `network.members`, `network.renew`, `network.revocations`. A light session refuses any other operation, and any head that is not a `stream` route.
- `PeerManager._admit_light` admits a light hello: it verifies the certificate, registers the session, and answers a full hello with purpose `call`. `_on_members` answers `network.members` (this node first, then the book nodes that have an address and are connected or alive). `membership.register_admin_operations` registers `network.renew` and `network.revocations` on the admin.
- `PeerManager._drop_session` is the only removal of a held session: it announces a light session that ends on `network.light_sessions` with the reason `ended`, `revoked`, `superseded`, or `expired`. A new session removal must use it. `_register_session` publishes `open`. `PeerManager.light_sessions` is local state and never replicates (`last_seen_at` is `PeerSession.last_used_at`, set by `serve_connection` for light sessions). `Network.light_stream_budget` limits the open streams of a light session; `membership.light_members` reads the admin grants (`member`, `labels`, `issued_at`, `expires_at`), and `_record_issue` keeps the times current on renewal.
- Invariants. I1: a light session never enters `PeerManager._book`, `_stackemic_network_nodes`, a view, a heartbeat, or a replication pull. I2: the signed bytes of a certificate are equal in Python and TypeScript for every vector. I3: a light member never accepts a connection; its transports refuse every incoming connection. I4: the secret key, the certificate, and the ticket secret never appear in a log or an error message.
- `framing.close_text(code, reason)` and `framing.parse_close_text(text)` build and read the close text. `PeerConnection.close(code, reason)` always has a code.
- `membership.certificate_ttl(runtime, names)` returns the shortest `Network.role_certificate_ttl_seconds` lifetime of the granted names, else `certificate_ttl_seconds`. Every issue site calls it.
- TypeScript `LightMember`: a close with 4001 means this member only when `memberState.revoked` does not name the other node (`noteRevoked`), because the member closes the session of a revoked full member with 4001 itself. `revocationsReadAt` and `checkRevocations` find a revoked full member that keeps its session open.
- The join answer (`membership._handle_join`) carries the invite `labels`. The TypeScript `MemberState.labels` keeps them and is the default of the hello; `LightMemberOptions.labels` replaces them.
- The shared vectors are `packages/stackemic/tests/fixtures/peer-vectors.json`. `STACKEMIC_WRITE_PEER_VECTORS=1 uv run pytest packages/stackemic/tests/unit/test_peer_vectors.py` writes them; the TypeScript tests read them.

Reach one node only with `await runtime.peers.connect(node_id)`.

Replication pulls use `view_sessions()` only.

`verify_record` does the member record check.

`_origins` reads member records, never the session list. A network task is never decided from member records: the network task runner uses `app.leases`.

`NetworkRuntime.protocols` and `NetworkRuntime.versions` are the only source of what a node announces. Never read the versions of a peer from anything other than its verified hello. Every network event that a browser needs goes through `app.live` (`network.nodes`, `network.replication`); do not add a second callback or poll for it.

The budget of `serve_connection` is `MAX_CONCURRENT_STREAMS` (32 requests at once), `MAX_OPEN_PEER_STREAMS` (64 open route and service streams of a full session), `Network.light_stream_budget` (the open route streams of one light session, 64 by default, at most `transport.MAX_LIGHT_STREAM_BUDGET` = 96 so that the requests and the budget fit in the bidirectional streams of a connection), and `HEAD_TIMEOUT_SECONDS` (10 s for the head of a stream). The iroh adapter allows `MAX_BI_STREAMS` (128) bidirectional streams. Its `_Calls` cancels the pending reads before `stop` and the pending sends before `reset`, because iroh-ffi holds one lock for a whole native call: run every native read and write through `_Calls.run`. `_Budget.request_slot` is the only way to take a request slot: it logs one warning per connection when a request has waited `SLOT_WAIT_WARNING_SECONDS` (5 s).

Never read a request body before taking a request slot. A stream head before hello is refused with `peer_unauthorized`.

Peer routes are identified on the wire by `RouteSpec.id`; resolve symbols only through `ManagedExecutionService.route_for_callable`. `NetworkRuntime.call_route` and `streams.open_route_stream` are the only senders of peer calls and route streams.

Peer state (connections, streams, pending dials, channel locks) belongs to the loop that `NetworkRuntime.start` records. `NetworkAPI` awaits every peer operation through `NetworkRuntime.on_loop`, and `PeerChannel` and `PeerForward` run their public methods on the loop that created them through `stackemic.mesh.loop.run_on_loop`. Runtime code on that loop calls the runtime directly. Never make a transport thread safe to serve a caller on another loop.

`PeerOpening` (`runtime/network/opening.py`) wraps an opener: it is awaitable once and an async context manager. `open_stream`, `forward`, and the stream methods of the typed peer facade return it.

Route streams are served by `PeerStreamService` in `runtime/network/streams.py`. A WebSocket route runs through `PeerWebSocketTransport`.

Capture listeners are installed on `session_local` and the engine in `stackemic.runtime.network.replication.capture.install_capture`. They record each ORM insert, update, and delete in the same transaction as the write. `_Capture._entry_for` finds the plan entry by the name of the mapped table, never by the model class: every class mapped to a replicated table is captured and gets the owner check in `before_flush`.

Rows of replicated framework tables (`model=None` in the plan) are written only through `write_framework_row`, which wraps the Core statement in `framework_write()` and records the change.

Remote changes are applied only inside `applying()`, one savepoint per change. Never call `Session.rollback()` inside that loop: it discards the whole transaction.

Row metadata in `_stackemic_replica_rows` is clocked by inserts and deletes only. Updates never move it. Keep this rule in capture and in apply.

`compact` deletes the changes that a later change of the same row replaces and that are older than `change_retention_seconds`. The log has no version vectors or floors. `_replaced` (`replication/apply.py`) uses the same rule (`covering` in `replication/covering.py`) for a received change whose origin clock is older than the retention time: the change is applied but not stored, because a stored change gets a new `log_position` and every peer reads it again. In an `owner` table the rule covers only changes of the current owner; a change of another node is stored, because its insert can still arrive.

`Network.data_permissions` (default `("admin",)`) names the permissions whose nodes hold replicated data. Read it from `runtime.config.data_permissions`; no other source decides data access. `COORDINATION_TABLES` (`replication/plan.py`) holds the names of the revocation, lease, and blob holder tables. A requester or origin without a data permission reads and writes only `COORDINATION_TABLES`. Its cursor key is `f"{plan_digest}:coordination"`, so a permission change restarts its cursor. `build_replication_plan` adds `data_permissions:<permissions>` to the plan selection, so a change of `data_permissions` changes the plan digest and restarts every cursor. `_origin_holds_data` (`replication/apply.py`) refuses a data change of an origin without a data permission with `_Discard`: the change is not stored in the log, so the node reads it again after its data permissions change.

`_origin_may_write` (`replication/apply.py`) applies the tenant rule to each remote change: the label of the change equals the tenant of the origin certificate, the tenant column of `values` equals the label, the stored row of a key keeps its tenant, and an insert of a tenant-bound origin carries the tenant column. A refused change is logged with `_refuse` and not applied. A node bound to a tenant writes only tables with a tenant column.

Each node keeps its changes in a local log (`log_position`). A node reads the log of each peer with one cursor for each lane (`_stackemic_replica_cursors`, primary key `(peer_node, lane)`). `repl.pull` takes `{epoch, lane, after, bulk_after, limit, max_bytes}` and answers `{epoch, changes, next_after, certificates}`. `lane` is `live` or `bulk`; `after` is the cursor of that lane and `bulk_after` is the bulk cursor of the requester, which the `live` lane uses to add the pending bulk changes of the parent rows of a live change (priority inheritance, `INHERIT_DEPTH` levels). An answer does not end inside a transaction (`(origin_node, txn_seq)`) unless the transaction alone passes the byte limit. The answer stops before the smaller message limit of the two nodes; `next_after` is then its last change. The cursor moves in the transaction that stores the batch. A cursor restarts at zero when the log epoch, the tenant of the node, or the replication plan digest changes.

`repl.nudge` takes `{epoch, live, bulk}`, the end position of each lane of the sender, and answers `{}`. The handler only schedules a pull of the sender when a lane of the same epoch is ahead of the in-memory cursor. The notifier (`replication/notify.py`) debounces commits and applies; the repair round (`sync_interval_seconds`) repairs a lost notice.

`ReplicationApplier` (`replication/applier.py`) is the only caller of `apply_batch` for pulled changes. It applies live items first, shares time with the bulk lane at a fixed weight, applies bulk items in slices that end between transactions, and retries the quarantine right after a change applies.

Invariant L1: a stored change never changes lane after the transaction that stored it commits. Invariant L2: the lane of a stored change is the local decision of the node that stored it, from its own `plan.live_tables`: a transaction is live when any of its changes is of a live table. `ReplicationPlan.live_tables` is not in the plan digest.

`txn` (the `origin_seq` of the first change of the origin transaction) travels with a change but is not in the signature (`SIGNED_FIELDS`): old logged changes are signed without it, so signing it would fail every stored change. A forwarder that changes `txn` changes only the grouping and the lane on the receiver, never a value.

The quarantine (`replication/quarantine.py`) reads at most 100 due rows per round. Remove quarantine rows only through `quarantine._remove` (`release`, `prune_old`, `enforce_limits`, `discard`): it makes the waiting changes of the same origin and row due. A `blocked` change takes the due time of the newest change before it and counts no attempts. `apply._runs_plan` reads the replication digest that an origin announces from `_stackemic_network_nodes`; a `schema_mismatch` or `unknown_table` change of an origin that announces the local plan is dropped (`ApplyResult.obsolete`). When `enforce_limits` removes rows of members, `apply._enforce_limits` deletes every cursor (`cursors.restart_all`), at most once in `cursors.RESTART_INTERVAL_SECONDS`.

`replication/resend.py` runs once in `NetworkRuntime.start`, before the replication loops. It records again the columns and deletes whose clock is the clock of an own change with an earlier fingerprint and of no own change with the current fingerprint: an `owner` row as an insert of the whole row at its oldest stale clock, then an update for each other stale clock; a `multi_writer` row as one update for each stale clock. Each change keeps that clock (`record_local_change(clock=...)`): the clock is not ticked and the row clocks are not written, so a newer value of another node wins on every peer. It skips `COORDINATION_TABLES`.

`replication/audit.py` (`record_unlogged_rows`) runs in `NetworkRuntime.start` after `resend_stale_rows`, and at the start of each round of `ReplicationSync.compaction_loop`. A failure there is logged and stops neither the start nor the compaction. For each row of an `owner` table outside `COORDINATION_TABLES` that this node owns (its `_stackemic_replica_rows` row names this node, or it has none), it folds the own changes of the row (and the admin's for an `admin_written` table) as `covering` keeps them, and records with `record_local_change` and a new clock: an insert of the whole row when the newest own life event is not an insert, an update of the columns that differ, or a delete for an owned row that is gone. `_same` compares a logged value after the bind and result processors of its column type, so a stored form that differs is recorded once and then matches. It reads pages of `PAGE_ROWS` without a lock and checks the differing rows again inside `runtime.boundary()` before it records them.

`release_relation` (`runtime/network/versions.py`) is the only rule that orders two releases. `PeerManager._warn_skew` raises the release events, and `NetworkRuntime.report_waiting` raises `replication_blocked`. Both call `NetworkRuntime.replication_event`, which publishes on the `network.replication` topic of `app.live`.

The admin is the node in `admin.id`. No decision reads the `permissions` column of the address book.

The admin stores the grant of each node, its role and permission names, in `_stackemic_network_grants`, which is local to the admin. A join expands the grant with the strict `Access.expand`. A renewal, the `members` view, and `grant_roles(add=, remove=)` use `membership.resolve_grant`, which calls `Access.resolve`: it returns `undeclared` names and `withheld` permissions (a missing `requires`) and never raises for them. Never write the resolved names back to the stored grant. `membership.grant_roles` reads and writes the grant inside one `runtime.boundary()`, which takes the write lock first.

`runtime/network/leaving.py` lists what a leave clears: `NETWORK_TABLES` always, and `SHARED_TABLES` with the tables of the replication plan, and the rows of `_stackemic_jobs` with an `origin_node`, when the operator discards data. `_refuse_local_references` reads the foreign keys from SQLite before the first delete, because shared files go before the commit. Add a new framework table with network state or shared data to one of them: a row that stays is recorded as the node's own by `record_unlogged_rows` and reaches the next network. `membership.leave` holds `application_fence` (`runtime/application_service/fence.py`) for the whole operation. The state row keeps the sequence and the clock of the node and gets a new log epoch.

A revocation row with `issued_before` `NULL` revokes the node. A row with a value is a cut-off: `NetworkRuntime.verify` refuses an older certificate with `CertificateSupersededError` unless the caller passes `allow_superseded`. Only the admin accepts a superseded certificate, and only as a renewal-only session (`PeerSession.renewal_only`), which serves `rpc.RENEWAL_ONLY_OPERATIONS` and nothing else. A node loads its own superseded certificate at start, so that it can renew it.

Two events start a renewal (`NetworkRuntime.request_renewal`): the node reads its own cut-off, or a peer refuses its certificate as superseded, at a dial or in a pull from the admin (`ReplicationSync._pull_peer`). The refused pull is the only signal for a member that has only the admin as a peer, because the cut-off itself comes through a pull.

`membership._read_grant` returns the grant and the issue time of the certificate from one `runtime.boundary()`. `grant_roles` takes its cut-off time inside the same lock, so a change is either in the certificate or has a cut-off after its issue time. Never take the issue time outside that transaction. `_on_renew` gives the new certificate to the session of the member with `PeerManager.take_certificate`, so the admin serves it in full at once.

Clocks are compared as text. `Hlc.decode` accepts only the canonical form (13 wall digits, 6 counter digits, a node ID), and apply quarantines a change whose clock does not name its origin as `invalid_change`.

The SQL guards let the statements of an ORM flush through only while `Session.flush` runs. A flush that `NotOwnerError` stops leaves them on.

A member record replaces the stored address of its node when it is newer and its address is dialable. A node reaches its relay after its hello, so its first address may name none. The first record version and the first beat come from the clock, so a restarted node never signs a lower version than its peers hold.

`close_revoked` closes revoked sessions and sessions whose certificate expired, and it closes their served streams with `PeerStreamService.close_node` (codes 4001, 4002, 4003 from `mesh/framing.py`). A superseded certificate closes the session, or makes it renewal-only on the admin. The replication applier calls `close_revoked` after it refreshes the revocations, so a replicated revocation closes the sessions at once (measured: 0.029 s on the admin, 0.063 s on a member); the heartbeat tick calls it as a backstop. Each heartbeat runs as its own task.

`admin_written` tables: `_admin_write_allowed` in `apply.py` is the one check that the revocation, lease, and admin-written tables share. The plan holds the entry `admin_written:<table>`. `PeerPrincipal` lives in `mesh/config.py` and carries the verified certificate. `stackemic-push` (`packages/plugins/push`) registers its tables through a `NetworkContribution`; its `PushSetting` table is admin-written and its registrations are `multi_writer`.

The heartbeat never reads revocations from the database: `NetworkRuntime.revocations_changed` (the CLI notice, `POST /_stackemic/runtime/network/revocations`) and the replication applier refresh the in-memory list.

`PeerManager.set_advertised` is the only writer of advertised values (`NetworkAPI.advertise` calls it on the network loop). `_schedule_push` is the only sender of pushed member records, at most once in `RECORD_PUSH_MIN_INTERVAL_SECONDS`. `_publish_node_changes` is the only publisher of `network.nodes` while the network runs; `_mark_nodes_changed` merges the calls of one loop turn. `NetworkRuntime._start_standby` publishes the own record of a node that serves without the network (`not_joined`, `membership_invalid`), and it starts the blob service, so local blobs work before a join. `NetworkRuntime.require_blob_store` is the check of the local blob methods; a fetch of a blob that the node does not hold also needs membership.

`NetworkRuntime.membership_problem` is the one check of the own membership files: the served start and `stackemic network status` call it, and a problem never fails the start. `membership._backup_membership` runs before every write over membership files (a join, an admin certificate that `network init` signs again).

`DispatchClient` asks a remote origin only when its member record is newer than the version it last answered without a job (`_asked`), or when its retry time has passed (`_retry`). Each `DispatchStore` write that changes the queued rows calls `_note_queued_change`, which sets `QUEUED_CHANGED_KEY` in `session.info`: `True` when a job became claimable (`enqueue`, `move`, the requeue in `expire`), `False` when queued rows only left (`claim`, `cancel` of a queued job, `Unplaceable` in `expire`). The commit calls `NetworkRuntime.queued_changed(new_work=...)`, which runs `PeerManager.recount_queued` on the network loop. `recount_queued` is the only reader of the queued counts, for the commits and the heartbeat, with one task at a time. New work makes `_refresh_own` sign a new version even when the record info is the same: a claim and a new job can leave the counts as they were, and a runner that asked at the current version asks again only for a newer one. A count that fails keeps the new work for the next own record. `PeerManager._take_record` wakes the job runner through `DispatchClient.origin_announced_work`. No timer paces job pulls.

`DispatchStore.move` is the only writer that changes the queue, payload, requirements, or order of a queued row. It is one `UPDATE` with `state = 'queued'`, and it adds 1 to `revision`. A claim needs the revision of its offer, and a refusal (`DispatchClient._refused`) counts only for its revision. `generation` counts claims; never use it for moves. `payload_fingerprint` stays the one of the enqueue.

`offer_at` (`created_at` minus the priority) is the order of the offers and the last column of `ix_stackemic_job_dispatch_claimable`. `offers` filters labels and skipped jobs in SQL: never filter its rows in Python after a `LIMIT`, because unsuitable jobs then hide suitable ones. `MAX_OFFER_SKIP` equals `MAX_REFUSALS`, so a runner can hide every refusal that it remembers. A claim sets `place_by` to `NULL`.

`DispatchClient._waiting` holds the jobs that the routing strategy left to a better node, by (origin, dispatch ID, revision), as (deadline, hidden until). A job waits once: after the deadline `decide` takes it. `nodes_changed`, which `PeerManager._take_record` calls when the resources of a record differ, ends the hiding and keeps the deadline. `_skip` removes entries `WAIT_KEPT_SECONDS` after their deadline.

`CapacityLedger` keys are `("dispatch", origin, dispatch_id)` for an admitted offer and its execution, `("job", job_id)` for a local job, and `("work", uuid)` for `capacity.reserve` and `capacity.try_reserve`. `JobRuntime._reservation` is the owner of a running entry; `withdraw` frees only an entry that did not start. `published()` moves a measured value by a full step only, `CapacityMonitor` announces a change once for each heartbeat, and a job that starts or ends calls `resources_changed()`.

Graphics memory in `CapacityLedger`: a reservation is pending until a measurement that started after `loaded()`. `_Reservation.shown` keeps the bytes in use for each measurement (`machine`, `card`, `shared`), because the machine and the cards are read at different times. `record` and `record_cards` take the time before the reading, never the time after it. Normal memory is pending only for `try_reserve` (`tells_memory`): a job and `reserve` never tell when they use it. `reserve` under the key of an admitted job keeps its card. A reservation on a card with `shared_memory` counts in the memory of the machine once (`machine_bytes`). `CapacityMonitor.ensure_measured` reads the machine before the first `try_reserve`. In a worker, `NetworkRuntime.take_work` asks the main process and waits for its answer.

Card readers: a known total with an unknown free amount counts as free in `CapacityLedger._free_cards`, so a reader that cannot read the use gives `None` for both. The readers of the operating system leave NVIDIA cards out while NVML answers, because the IDs differ. `JobDemand.accepts` filters the vendor and `dedicated_first` orders the cards; each place that chooses a card uses both.

`DispatchClient.admission_changed` runs on the network loop and ends the waits of the refusals. It keeps the failure counts and the retry times of network failures. It sets the retry time of an origin to now and never removes it: an origin without a retry time is not asked until its record changes. `pull_one` compares `_admission_changes` and the time before its request, so that a change or a wait that ends during the request is not lost.

`_stackemic_vectors` is a replicated framework table with the `multi_writer` policy. The plan holds it when the application sets `vectors=`. Only `ReplicatedVectorBackend` writes its rows, and only `VectorReplica.materialize` writes the local vector index.

Limits against floods: `rpc.PRE_HELLO_MAX_BYTES` (16 KiB, one request at a time before hello), `peers.MAX_PENDING_CONNECTIONS` (64 connections waiting for their hello), `peers.MAX_PENDING_PER_NODE` (2 per remote node ID; the global cap evicts the oldest), `protocol.HELLO_TIMEOUT_SECONDS` (5.0 s) and `protocol.JOIN_TIMEOUT_SECONDS` (15.0 s, for join connections), `dispatch.MAX_RENEW_ITEMS` (1024 items per `jobs.renew`), `members.MAX_RECORD_BYTES` (32 KiB), `peers.MAX_BOOK_NODES` (1024 nodes and 1024 beats per heartbeat), `peers.MAX_ADVERTISED_BYTES` (16 KiB), and the `PeerAddress` size limits (32 direct addresses). Keep a limit on every value a peer sends.

`DispatchStore.delete_finished` is the only deleter of `_stackemic_job_dispatch` rows; the retention sweep of the durable jobs (`runtime/jobs/retention.py`) calls it for terminal rows older than `JobsConfig.finished_retention_seconds`, one queue at a time through `ix_stackemic_job_dispatch_claimable`.

`_stackemic_job_dispatch.tenant` holds `current_tenant()` at enqueue, and `DispatchStore.claim(tenant=...)` gives a runner bound to a tenant only the jobs of that tenant. The tenant guard refuses a job enqueue inside a trusted tenant scope. `repl.digest` refuses a caller bound to a tenant. The column exists from network schema version 3; `migrate_network_schema` upgrades versions 2 to 7 in place. Network schema version 8 adds `_stackemic_vectors`.

`DispatchStore.offers` and `DispatchStore.claim` take the required `operations` of the runner.

Blob code lives in `stackemic.runtime.network.blobs`: `BlobStore` (disk and records, synchronous), `BlobService` (locks, `blob.read`, `blob.pieces`, fetch), and `download.py` (`choose_piece_list`, `PieceFetch`). `BlobAPI` in `api.py` is the only reader of `current_tenant()` for blobs.

`BlobStore` file methods and record writes (`record`, `forget`) run in `asyncio.to_thread`; record reads (`visible`, `grant`) run on the event loop thread.

`BlobAPI` (`put`, `fetch`, `delete`) and `NetworkAPI.call_owner` carry out the write rule by checking `Session.holds_write_transaction()`; a second SQLite writer would wait for the busy timeout of the request's own lock.

`PieceFetch` (`blobs/download.py`) runs one fetch attempt. Each worker keeps its own adaptive message limit; after a read times out, the halved limit is the ceiling for the rest of that worker's reads.

`blob.pieces` takes `{sha256, tenant}` and answers `{size, tenant, pieces}` (base64 of the raw piece digests). `BlobStore.install` writes `pieces/<sha256>` before the object; `piece_list` is the only path that rebuilds a missing list.

`piece_bytes` and `piece_count` compute that layout. Never make them configurable.

`_stackemic_blobs` has the primary key `(sha256, tenant)`; `tenant` is `""` for a blob without a tenant. One object file serves every record of a digest.

`blob.read` takes `{sha256, tenant, offset, length}` and answers `{size, tenant, data}` with base64 data of at most `chunk_bytes(max_message_bytes)` bytes (`READ_ENVELOPE_BYTES` = 4096). A blob outside the scope of the reader answers `blob_not_found`.

Objects are installed with `os.replace` after `fsync` and are read-only (`0400`). Never write to an object path.

`_stackemic_blob_holders` is a replicated framework table with the `owner` policy. Only `BlobStore.record` inserts its rows, and only `BlobStore.forget` and `BlobStore.forget_all` delete them. Each change carries the tenant of the blob, so a node bound to another tenant never receives it.

`BlobService.collect_garbage` deletes a digest only when no record is pinned and `BlobStore.collectable` finds, for each record, another holder without a tenant or in the tenant of the record. It never deletes the only copy that a tenant can read.

`_stackemic_files` is a replicated framework table with the `multi_writer` policy. The plan holds it only when a file scope is not local. It indexes the files with a network scope in the files API (`stackemic.files`). Only `FileSync` writes its rows.

`_stackemic_job_schedules` is a replicated framework table with the `multi_writer` policy. The plan holds it when a scheduled job has a network scope. Only the schedule loop of the durable jobs writes its rows. `_stackemic_job_node_schedules` holds the schedules of the local jobs and never replicates.

The `fetch_tree` staging directory is named `.<name>.staging-<uuid4 hex>`.

</notes.node-network-agent-notes.root>
