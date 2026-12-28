# `stackemic.runtime.network.replication`

Replication between the nodes of a network of the tables whose network scope is not `"local"`.

`runtime/boot/app/network_scopes.py::bind_network_scopes` resolves every scope once on `ConfigGraph`. The plan, the vector backend, and the file sync read the resolved scopes there.

- `plan.py` builds the replicated tables from the graph scopes and computes the plan digest. The digest also covers the network vector indexes and the file scopes.
- `capture.py` records each ORM insert, update, and delete as a signed change in the
  writer's transaction, and refuses SQL that writes a replicated table any other way.
- `signing.py` signs and verifies the canonical bytes of a change with the origin node key.
- `apply.py` applies remote changes: signature, origin certificate, tenant, owner and
  last-writer-wins rules, one savepoint per change, cursor stored with the batch.
- `quarantine.py` holds the changes that cannot apply yet: backoff, wake-ups, caps, age.
- `cursors.py` keeps one read position per peer log (epoch, tenant, plan digest).
- `sync.py` serves `repl.pull` and `repl.digest`, runs the pull loop, and compacts the log.

Every state transfer is a signed change; no rows, tombstones, or snapshots are copied.
The result of apply does not depend on the order in which changes arrive. Capture
refuses a change that a pull answer cannot carry, so every peer can read every log to
its end.
