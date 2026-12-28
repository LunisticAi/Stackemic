# Architecture Overview

Find the folder that owns a behavior before you change it. Read this page, then the page for the
boundary that you change.

## Follow a request through the layers

An adapter only translates. Core runs everything between the transport and your endpoint.

```text
request (HTTP, MCP, CLI)
   │
   ▼
packages/adapters/*   reads the transport input, registers the routes
   │
   ▼
core                  coercion, Session, policies, transaction, errors
   │
   ▼
your endpoint ──▶ Session ──▶ SQLite
   │
   ▼
packages/adapters/*   writes the transport response
```

Every adapter projects from one application graph. See
[Stackemic graph interface](05-application-graph.md).

## Find the owner of a behavior

`<core>` is `packages/stackemic/src/stackemic`.



| Folder | Owns |
| --- | --- |
| `<core>/core` | Models, endpoint contracts, composition, execution |
| `<core>/runtime` | Application assembly, lifecycle, jobs, node network, generated artifacts |
| `<core>/databases` | SQLite binding, backups, Alembic integration |
| `<core>/adapters/sdk`, `<core>/plugins/sdk` | Contracts that adapters and plugins implement |
| `<core>/client` | Python client transport |
| `<core>/tooling` | The `stackemic` command |
| `packages/adapters/*` | Transports and other surfaces |
| `packages/plugins/*` | Capabilities that an application adds explicitly |


[Stackemic Contributor Documentation](../00-overview/01-index.md) shows the other folders. Telemetry is a plugin (`stackemic.plugins.telemetry`), not an adapter concern. File uploads use one
public contract: `from stackemic.storage import UploadFile`.

## Open the right file



| To change | Edit |
| --- | --- |
| Starlette route construction | `packages/adapters/starlette/src/runtime/routes.py` |
| Starlette request reading | `packages/adapters/starlette/src/request.py` |
| Starlette response writing | `packages/adapters/starlette/src/response.py` |
| TypeScript browser entry point | `packages/clients/typescript/src/browser.ts` |
| TypeScript Node entry point | `packages/clients/typescript/src/node.ts` |
| TypeScript Vite entry point | `packages/clients/typescript/src/vite.ts` |
| TanStack client plugin | `packages/clients/plugins/tanstack/src/plugin.ts` |
| Core Python tests | `packages/stackemic/tests/` |



## Keep the boundaries



| Do not | Do this instead |
| --- | --- |
| Put business behavior in an adapter | Keep it in the endpoint or in a service that the endpoint calls |
| Create a second repository layer over `Session` | Use `Session` in the endpoint |
| Add a compatibility import or alias for another module path | Import from the package that owns the code |
| Copy an adapter into the core package | Keep it in `packages/adapters/*`; core stays focused on core and runtime |



Each boundary has its own page:

- [Persistence](02-persistence.md)
- [Runtime](03-runtime.md)
- [Request Pipeline](04-request-pipeline.md)

## Make a change

1. Name the owner of the behavior and its public contract.
2. Read the existing symbols and imports before you move code.
3. Decide who owns the transaction, the runtime, and the transport.
4. Change the documentation template when a durable contract changes.
5. Run the smallest check that owns the change, then the wider ones.

For example, after a change to a contributor page:

```bash
python tools/check_docs_topology.py --family contributor
```

```text
Stackemic documentation topology is valid.
```

## Next steps

- Write a plugin or an adapter: [Author extensions](../02-extensions/01-author-extensions.md)
- Change the documentation: [Documentation authoring](../03-operations/05-documentation.md)
