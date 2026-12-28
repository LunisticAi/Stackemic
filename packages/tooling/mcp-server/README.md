# Stackemic MCP

`stackemic-mcp` is the local developer MCP server for Stackemic projects. It is built as a
Stackemic application and projects route-only `Project`, `Projects`, and `Runtime` stacks through
the FastMCP adapter.

```bash
python -m pip install "stackemic-mcp>=0.3,<0.4"
stackemic-mcp --project-root /absolute/path/to/project
```

Application runtime controls discover `stackemic.apps` declarations in trusted project manifests.
Workspace applications start through the project's prepared `.venv`, or through
`uv run --no-sync` when no `.venv` exists. Do not inject application packages into the MCP tool
environment. Cache-known runtimes remain observable and stoppable without a local package import.

The server exposes project inspection, validation, endpoint explanations, bounded
graph access, a trusted multi-project catalog, and local application runtime operations over stdio.
It does not open a network listener or provide source mutation, shell, test execution, live endpoint
invocation, or migration tools.

## Application structure

```text
src/stackemic_mcp/
├── app.py
├── server.py
├── runtime.py
├── domains/
│   ├── project/
│   │   ├── stack.py
│   │   └── contracts.py
│   ├── projects/
│   │   ├── stack.py
│   │   └── contracts.py
│   ├── runtime/
│   │   └── stack.py
└── integrations/
    ├── analyzer.py
    ├── projects.py
    └── runtime_control.py
```

`app.py` is the only composition root. The domain stacks define the MCP tools and resources.
Filesystem analysis, project discovery, and runtime control enter endpoint context through
`runtime.py`; transport behavior remains in the FastMCP adapter.

Analysis tools accept an optional opaque `project_id`. When omitted, they use the project
configured by `--project-root`. Use `projects_list` and `projects_get` to select another project
below the configured trusted roots. Runtime logs return structured records through bounded,
filterable snapshots with signed snapshot cursors; they do not provide live-follow streaming.

Integration tests use real FastMCP clients for every tool, resource reads, validation failures,
concurrent fixed-root isolation, in-process transport, stdio transport, and clean installed wheels.

Repository contributors can install and verify the current checkout as a uv tool:

```bash
make preprod-install
make preprod-info
```

`preprod-install` builds local wheels for Stackemic, FastMCP, and this package, installs
them into the `stackemic-mcp` uv tool environment, then runs a real stdio MCP smoke test.

Full documentation: [`docs/user/06-capabilities/13-developer-tools.md`](https://github.com/Lunisticai/Stackemic/blob/main/docs/user/06-capabilities/13-developer-tools.md)
