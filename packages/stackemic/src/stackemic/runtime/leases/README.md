# `stackemic.runtime.leases`

Leases: the one coordination primitive. Every network task runs under a lease.

- `clock.py` owns `boot_clock()`, which never goes back and keeps counting while the machine sleeps, and `ManualClock`, the only test aid for deadlines.
- `policy.py` owns `LeasePolicy`: the permissions that a holder needs, by exact name (the network tasks with a permission) and by prefix (`Network.lease_permissions`).
- `authority.py` owns `LeaseAuthority`, the only implementation of the lease rules, with `MemoryLeaseStore` (local leases) and `TableLeaseStore` (the replicated `_stackemic_leases` table).
- `client.py` owns `LeaseClient`, which is `app.leases`: scope choice, the call to the authority, renewal (`keep`), and `hold`.

The `Lease` handle, its records, and the checks of names, time limits, and metadata live in `stackemic.mesh.leases`. The lease errors live in `stackemic.mesh.lease_errors`.

The network operations that serve the authority live in `stackemic.runtime.network.leases`. The network task runner is `stackemic.runtime.network_tasks`.

## Design rule
Only `LeaseAuthority` decides who holds a lease. A holder counts its deadline from the time it sends a request, the authority counts from the time it receives it, and another node can take the lease only after the authority deadline plus `lease_grace_seconds`. A call for a held lease never waits past the holder deadline, and the runner cancels a network task at the holder deadline at the latest. When the authority cannot be reached, nobody acquires or renews. A caller without a permission that the policy asks for cannot acquire or renew, but can release.
