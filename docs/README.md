# Stackemic documentation

User path starts at [installation](user/01-start/01-install.md), then the
tutorial track: one project-tracker application built across eight chapters and one
[frontend lesson](user/02-tutorial/02-frontend.md) —
[first application](user/02-tutorial/01-first-app.md) through
[plugins](user/02-tutorial/09-plugins.md) — covering HTTP, a terminal CLI, MCP,
hybrid stacks, Constellations, context services, Orbits, and plugins.

The [user overview](user/00-overview/01-index.md#find-your-way) names where each section starts:

- [Guides](user/03-guides/01-plugin-activation.md): standalone procedures for one task,
  such as plugin activation, publishing outputs, React Query, and browser agents.
- [Basics](user/04-basics/00-stacks.md): Stack, models, endpoints, Session,
  transactions, request contracts, and queries.
- [Composition](user/05-composition/02-stack-inheritance.md): inheritance, hybrid
  stacks, Constellations, Factories and Artefacts, Orbits, child applications, and ownership.
- [Capabilities](user/06-capabilities/00-plugins.md): application tasks for data, jobs,
  request policies, streaming, clients, and developer tools, plus generic
  [Plugins](user/06-capabilities/00-plugins.md) and [Adapters](user/06-capabilities/01-adapters.md).
- [Plugins](user/07-plugins/01-audit.md): named plugin packages.
- [Adapters](user/08-adapters/01-starlette.md): named adapter packages.
- [Operations](user/09-operate/01-testing.md): testing, security, production,
  observability, troubleshooting, migration, and recovery.
- [Reference](user/10-reference/01-stackemic-constructor.md): exact contracts for the
  constructor, endpoint decorators and autostart, SQLite options, query helpers, error
  mapping, client artifacts, and manifests.

Contributors use [developer architecture](developer/01-architecture/01-overview.md),
[extension SDK](developer/02-extensions/01-author-extensions.md), and
[repository operations](developer/03-operations/01-ci.md).

## Supported contracts

- runtime tools: `mode="auto"` fails closed to production. Loopback DevTools
  and artifacts require explicit development mode or `runtime_tools` override.
- Readiness: configurable timeout plus plugin-contributed checks.
- Request timeout: `request_timeout_seconds` covers non-streaming requests and
  streaming preflight through response readiness, not active stream lifetime.
- route resilience: stricter async deadlines and application-owned concurrency
  bulkheads.
- Migrations: the standard `alembic` commands, and `stackemic migrate init|upgrade|reset`.
  The production upgrade takes a verified SQLite backup and stops the runtime first.
- Input coercion: typed adapter coercion only through Pydantic `TypeAdapter`.
- Export metadata: fail-closed contract with explicit export errors only.
- Scheduler: explicit `SchedulerConfig` contract.
- Developer MCP: fixed-root local workspace analysis and runtime-cache access.

The correctness lane excludes benchmarks; warnings run in a dedicated strict lane.

Examples follow current DX rules:

- endpoint methods use `self` first;
- import `Session` from `stackemic`;
- use decorator-driven HTTP behavior;
- use one `database=` object at runtime;
- keep Python tests under `packages/**/tests`.
