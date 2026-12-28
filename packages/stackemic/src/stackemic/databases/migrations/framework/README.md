# `stackemic.databases.migrations.framework`

Stackemic's own Alembic revisions. The revision files ship in the wheel.

## Revisions
- `jobs_0001_durable_jobs.py`
  - branch `durable_jobs`
  - durable job tables
- `jobs_0002_requirements.py`
  - follows `jobs_0001`
  - adds the requirements of each durable job
- `mesh_0001_node_network.py`
  - branch `node_network`
  - node network tables
- `mesh_0002_invite_application.py`
  - follows `mesh_0001`
  - binds every node network invite to the application that it admits
- `mesh_0003_change_lanes.py`
  - follows `mesh_0002`
  - adds the transaction ID and the lane of each change, and one replica cursor per peer and lane
- `mesh_0004_access_grants.py`
  - follows `mesh_0003`
  - renames the address-book roles to permissions, replaces revocation serials with certificate cut-offs, and adds the admin grants
- `mesh_0005_job_moves.py`
  - follows `mesh_0004`
  - adds the revision and the offer time of each routed job, and removes the placement deadline of jobs that a runner claimed
- `mesh_0006_light_members.py`
  - follows `mesh_0005`
  - records the member kind, the labels, and the certificate times of each grant, and the labels of each invite
- `hotswap_0001_metadata.py`
  - branch `hotswap`
  - hotswap metadata table

The `durable_jobs`, `node_network`, and `hotswap` branches are one Alembic version location,
`stackemic.databases.migrations:framework`. It is always listed in `version_locations`, so every
database that upgrades to `heads` gets the framework tables. Their heads are rows of
`alembic_version`.

## Rules
- A revision file has a `revision` identifier, a `down_revision`, and `upgrade` and
  `downgrade` functions.
- A framework revision only creates its tables. It adopts no table that another writer created.
