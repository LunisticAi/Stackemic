# Stackemic Contributor Documentation

For people who change the framework itself: where each part lives, which page to
read, and which checks to run. To build an application, start at
[Why Stackemic](../../user/00-overview/01-index.md).

## Find the code you want to change

```text
packages/
├─ stackemic/src/stackemic/
│    ├─ core/       framework contracts and composition
│    ├─ runtime/    application runtime and lifecycle
│    └─ ...         one folder per area: query, factory, vectors, ...
├─ stackemic/tests/  Python tests of the framework
├─ adapters/         transports and backends: Starlette, FastMCP, LanceDB
├─ plugins/          opt-in behavior: auth, caching, audit, ...
├─ clients/          TypeScript client and its plugins
├─ apps/             DevTools, editor and agent extensions
├─ push-relay/       push relay server
├─ distributions/    the `stackemic` distribution
└─ tooling/          language server and MCP server
examples/            runnable applications
tools/               repository checks, release and docs automation
.github/             CI workflows
.docsdoc/templates/  source of the docs, agent files, and skills
```

## Read the page for your change



| You change | Read first |
| --- | --- |
| A module boundary or runtime ownership | [Architecture Overview](../01-architecture/01-overview.md) |
| Schema or persistence | [Persistence](../01-architecture/02-persistence.md) |
| Startup, processes, threads | [Runtime](../01-architecture/03-runtime.md) |
| Request parsing and validation | [Request Pipeline](../01-architecture/04-request-pipeline.md) |
| What adapters read from the application | [Stackemic graph interface](../01-architecture/05-application-graph.md) |
| A new plugin or adapter | [Author extensions](../02-extensions/01-author-extensions.md) |
| The adapter or plugin SDK | [Extension SDK reference](../02-extensions/02-sdk-reference.md) |
| The FastMCP adapter | [FastMCP Adapter](../02-extensions/03-fastmcp.md) |



## Check your change

Run these from the repository root. Start with the test file that covers your
change, then widen.

```bash
uv run python -m pytest packages/stackemic/tests/unit/test_agents.py
make format        # sort imports and format with Ruff
make format-check  # format, imports, complexity budgets
make typecheck     # core and extension packages
make docs-check    # documentation and examples
make test          # maintained tests for your platform
```

`CONTRIBUTING.md` lists the prerequisites, the other test targets, and the pull
request steps.

## Run repository operations

These pages live in the repository under `docs/developer/03-operations/`. They
are not published on the website.

| File | Use it to |
| --- | --- |
| `01-ci.md` | understand the CI workflows |
| `02-releasing.md` | release |
| `03-release-recovery.md` | recover a partial release |
| `04-postmortems.md` | write a postmortem |
| `05-documentation.md` | change documentation |
| `06-repository-instructions.md` | change agent instructions |

Never edit generated documentation: edit its source under `.docsdoc/templates/`.
