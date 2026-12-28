# `stackemic.runtime.jobs`

Application-owned durable job runtime.

- `config.py` validates worker, lease, attempt, and retry settings.
- `schema.py` defines the job tables, such as `_stackemic_jobs`. The tables belong to the
  `durable_jobs` Alembic branch (revisions `jobs_0001` and `jobs_0002`, in `stackemic.databases.migrations`). The
  branch is always in `version_locations`, so `alembic upgrade heads` and `stackemic migrate
  upgrade` create and upgrade the tables for every application. Bootstrap startup does the same in
  development. Verify-mode startup only
  reads them and fails with `schema_not_ready` unless the branch is at head.
- `store.py` owns every fenced state transition and short transaction.
- `write_gate.py` admits one job store write at a time per engine and process. A write takes the gate before its pool checkout, so a write that waits holds no pooled connection, and asynchronous writes wait before their thread hop.
- `contention.py` classifies SQLite writer contention and computes bounded jitter.
- `registry.py` indexes the `@job` operations of `ConfigGraph.jobs`.
- `scheduling.py` owns the schedule loops. Each loop is a lease-backed `NetworkTask`. A scheduled job with the local scope fires on each node (`stackemic.jobs.node-schedules`, local lease, table `_stackemic_job_node_schedules`, never replicated). A scheduled job with a network scope fires once for the network, under the admin lease `network.stackemic.jobs.schedules` (table `_stackemic_job_schedules`, enqueued to its queue). `ScheduleLoop` checks the lease before each commit, so a lost lease rolls the firing back.
- `execution.py` exposes checkpoint and terminal boundary contexts.
- `runtime.py` owns heartbeats, bounded concurrency, retry, and shutdown. One claimer task claims one job at a time while one of the `max_concurrent_jobs` slots is free, and runs each claimed attempt in its own task. Each claim reads its candidate first, without a transaction, and takes the SQLite writer lock only for the conditional `UPDATE` of that job and the `INSERT` of its attempt. A claim that stops while it reads blocks no writer, and a poll that finds no job takes no writer lock. The `UPDATE` matches only an unchanged row of an operation below its running limit, so concurrent claims of one job give one attempt.

The column `requirements` of `_stackemic_jobs` keeps the requirements of each job. `runtime.py` reserves their demand in the capacity ledger for as long as an attempt runs.

A job has one network scope. `@job(queue=)` declares it, `Network(scopes={operation: ...})` overrides it, `Network(scope="network")` gives the queue `"default"` to every job that declares nothing, and `self.jobs.enqueue(..., queue=)` overrides it for one call. `"local"` runs the job on this node. Any other value is a queue name.

Async `@job` handlers execute without a bound Session. Only checkpoint and
finish boundaries bind fresh application transactions. The runtime retries typed
SQLite writer contention without replaying an entered checkpoint body.
