<!-- docsdoc:codebase-links:start -->
## DocsDoc codebase guidance

Read a file below only when your task needs its guidance.

- `.docsdoc/codebase/user/06-capabilities/17-network-tasks-and-leases.md`
<!-- docsdoc:codebase-links:end -->

<notes.network-tasks-leases-agent-notes.root>

# Agent notes for network tasks and leases

`@network` is `stackemic.core.models.decorators.network`. It stores `_stackemic_network_metadata` on the original function and returns a `NetworkMethod`. Stack and model classes collect it in `_subclass_network_methods` and `__network_methods__`, next to the job registries.

`config_builder.add_stack_network_tasks` writes one `NetworkTaskSpec` for each method into `ConfigGraph.network_tasks`.

Two network tasks with one name in one graph raise `ValueError("Duplicate network task name: ...")`.

`runtime/network_tasks.py` owns the runner. `stack_network_task_entries(app)` builds the entries of the Stack network tasks, `plugin_network_task_entry(app, task)` builds the entry of a plugin network task, and the schedule loops are two more `NetworkTask` entries.

A Stack network task runs through an `ExecutionRequest` with `state={"lease": lease, ...}` and `build_endpoint_context`, as a job does. `lease._transaction` opens a detached `ExecutionScope`, checks the lease, yields, checks again, and calls `mark_success()`.

The scope kind is `"network_task"` in `stackemic.mesh.scope`. `mode_default("network_task", mode)` gives the mode value, and `validate_network_task_scope` refuses any other value. `bind_network_scopes` writes `NetworkTaskSpec.scope`; `Network.__post_init__` validates an override key that carries `_stackemic_network_metadata` with `validate_network_task_scope`.

`LeaseClient` is `app.leases`. `LeaseAuthority` is the only implementation of the lease rules; do not add a second one. `MemoryLeaseStore` serves local leases and `TableLeaseStore` serves `_stackemic_leases`, which replicates with the owner policy and is accepted only from the admin origin (`_lease_allowed` in `replication/apply.py`).

Lease writes go through `insert_row` and `update_row`, so they replicate. A renewal writes no row: deadlines live in the memory of the authority.

Network scope on the admin node calls `NetworkRuntime.lease_authority` in a thread. On any other node it calls `leases.acquire`, `leases.renew`, or `leases.release` over the wire with a timeout of `min(rpc_timeout_seconds, ttl_seconds / 3)`. A renewal or a release also ends at the holder deadline, connection included.

`LeaseClient._network_call` turns a 403 answer of the authority into `LeaseRefused`, and does not mark the authority unreachable. Every other failure is `LeaseUnavailable`.

Tests replace `NetworkRuntime.lease_clock` with a `ManualClock` before the network starts.

`LeasePolicy` in `runtime/leases/policy.py` holds the reserved names (`names`) and the prefixes (`prefixes`). `lease_policy(runtime)` in `runtime/network/leases.py` builds it from the network task entries of the node (`NetworkTaskRunner.entries`) and `Network.lease_permissions`.

The check lives in `LeaseAuthority`, not in the network operations, because the admin node calls the authority directly with `NetworkRuntime.permissions`. `acquire` raises `LeaseRefused` before it reads the store; a refused `renew` returns `False`.

`leases.acquire` and `leases.renew` pass `frozenset(certificate.permissions)` of the session. The `leases.acquire` handler turns `LeaseRefused` into `PeerUnauthorizedError`.

The lease name rule is `LEASE_NAME` in `stackemic.mesh.config`, so `Network` validates the prefixes without an import of the runtime.

`release-lease` creates a `LeaseAuthority(TableLeaseStore(runtime), ...)` and calls `force_release`. It must keep the admin check (`membership.is_admin`) and the error `MembershipError("Only the network admin can release a lease.")`.

`NetworkTaskRunner._stop_task` applies the stop budget. The per-round permission check is `NetworkRuntime.has_permission(entry.permission)`.

</notes.network-tasks-leases-agent-notes.root>
