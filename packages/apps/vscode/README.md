# Stackemic for VS Code

The Stackemic extension adds language support for Stackemic applications in VS Code. It shows
diagnostics, hovers, inlay hints, completions, symbols, and semantic tokens for Python files, and it
shows the app graph of your application on the framework objects.

The extension bundles the Stackemic language server (`stackemic-lsp`). You do not install the server
in your project.

## Requirements

- VS Code 1.116.0 or later.
- A Python 3.11 to 3.14 interpreter. It creates the server environment, so it needs the `venv`
  module. `ensurepip` and `pip` are not needed.
- Install the VSIX variant that matches the Python minor version in `stackemic.server.bootstrapPython`,
  or the one found automatically.
- For the app graph: a Python environment with Stackemic installed. The application is imported in
  that environment (see below).

## What it does

The Stackemic Activity Bar contains two views:

- **Workspace** shows the lifecycle state and the recovery controls of each workspace folder.
- **Routes** groups the discovered routes by workspace and owner. Selecting a route opens its source
  location.

The status bar opens a workspace action menu. Startup failures show a Retry action and a link to the
diagnostic output.

## Workspace Trust

The extension starts no language server until VS Code grants Workspace Trust. In Restricted Mode,
commands such as `Stackemic: Show Output` remain available. Granting trust starts the server once.

VS Code treats these workspace settings as restricted, because they control executable or imported
code: `stackemic.server.bootstrapPython`, `stackemic.lsp.args`, `stackemic.metadata.module`,
`stackemic.metadata.python`, `stackemic.metadata.importPaths`, `stackemic.metadata.symbol`,
`stackemic.metadata.timeoutMs`, and `stackemic.metadata.artifactsPath`.

## How the extension finds the project

With `stackemic.enabled` set to `auto` (the default), the extension starts Stackemic in a folder only
when a `pyproject.toml` declares Stackemic. A file declares Stackemic when it depends on `stackemic` or
on any `stackemic-*` distribution, such as `stackemic-core`, or when it has a `[tool.stackemic]` table.

The extension reads the folder root first, then its subfolders up to two levels down, in name order.
It skips hidden folders, `node_modules`, `venv`, `env`, `__pycache__`, `build`, `dist`,
`site-packages`, and `trees`. The shallowest match is the project root. The language server starts
there and serves the Python files under it. Unrelated Python workspaces do not trigger the server
installation.

Use `on` to start a folder without a match. The folder root is then the project root. Use `off` to
keep a folder dormant.

Multi-root workspaces run one language server per workspace folder. A failed folder does not stop the
healthy folders.

## How the extension finds Python

The extension uses two Python environments:

- **Server environment.** The extension creates its own environment in VS Code storage and installs the
  bundled `stackemic-lsp` into it. The bootstrap Python comes from `stackemic.server.bootstrapPython`.
  When that setting is empty, the extension discovers a Python automatically. Your project does not
  need its own `stackemic-lsp`.
- **Project environment.** The application is imported in your project's Python, because the server
  environment does not contain your project's dependencies. The extension uses, in this order:
  1. `stackemic.metadata.python`, when it is set;
  2. the `.venv` found from the project root up to the repository root;
  3. the Python of the server environment.

  The project's Python must have Stackemic installed.

The server environment is reused only after its Python and server version are verified.

## Application graph

The server finds your application without settings when the project installs a `stackemic.apps` entry
point with the value `stackemic.runtime.application_service.file_exports:application`. In that case it
loads `api` from `app.py` in the project root. Use `stackemic.metadata.module` and
`stackemic.metadata.symbol` to select another application.

The graph shows:

- a Stack: its table, route base, and endpoint count, such as `items · /api/items · 2 endpoints`;
- fields that the framework generates, such as `+ created_at, updated_at`;
- a field: `PK`, `required`, `unique`, or `→ table` for a foreign key;
- an endpoint: its full path, `auth required` when the route requires it, and the role and type of
  each parameter;
- a `Session` call: `select`, `insert`, `upsert`, or `delete`, and the table;
- the `Stackemic(...)` app: its id, Stack count, and route count.

The graph reloads when you save a file. When it does not load, the problem appears on the
`Stackemic(...)` call and the status bar shows `Stackemic: graph not loaded`. Without the graph, the
extension still shows the diagnostics from the source.

Metadata is scoped per owning application. The Git worktree is the default application root. A plugin
with a `plugin.json` file that has a `stackemic_orbit` mapping forms its own application root:

```json
{
  "stackemic_orbit": {
    "module": "planner.app",
    "symbol": "orbit",
    "import_paths": ["src"],
    "artifacts_path": ".stackemic/artifacts"
  }
}
```

`module` is required. `symbol` defaults to `orbit`. Relative paths resolve from `plugin.json`.

## Settings

Set these in the VS Code settings, at the user or the workspace level.

| Setting | Default | Purpose |
| --- | --- | --- |
| `stackemic.enabled` | `auto` | `auto` starts only where a project declares Stackemic. `on` always starts the folder. `off` never starts it. |
| `stackemic.metadata.module` | `""` | Python module that exports your application, for example `shop.app`. Empty means source-only analysis. |
| `stackemic.metadata.symbol` | `app` | Export name of the application inside the module. |
| `stackemic.metadata.importPaths` | `[]` | Import roots for the application module, for example `src`. Relative paths resolve from the workspace folder. |
| `stackemic.metadata.python` | `""` | Python interpreter that imports the application. Empty uses the project `.venv`, then the server Python. |
| `stackemic.metadata.artifactsPath` | `""` | Stackemic metadata artifact directory that holds `stackemic.artifacts.json`, for example `.stackemic/artifacts`. Use a directory, not a file path. |
| `stackemic.metadata.timeoutMs` | `10000` | Maximum time in milliseconds to load live metadata. A timeout is shown as temporary unavailability. |
| `stackemic.server.bootstrapPython` | `""` | Python used only to create the server environment. Empty uses automatic discovery. |
| `stackemic.lsp.args` | `[]` | Extra arguments for `stackemic-lsp`. Use them only for language server troubleshooting. |

## Commands

- `Stackemic: Show Workspace Status` (`stackemic.showStatus`)
- `Stackemic: Restart Language Server` (`stackemic.restartLanguageServer`)
- `Stackemic: Show Output` (`stackemic.showOutput`)
- `Stackemic: Open Routes Explorer` (`stackemic.showRoutes`)
- `Stackemic: Open Application Configuration` (`stackemic.showStackemicConfig`)
- `Stackemic: Explain Endpoint` (`stackemic.explainEndpoint`)
- `Stackemic: Show Metadata Snapshot` (`stackemic.showMetadataSnapshot`)
- `Stackemic: Refresh Metadata` (`stackemic.refreshMetadata`)
- `Stackemic: Open Route Source` (`stackemic.openSource`)
- `Stackemic: Open Workspace Settings` (`stackemic.openSettings`)
- `Stackemic: Enable for This Workspace` (`stackemic.enableWorkspace`)

The extension writes startup and server diagnostics to the `Stackemic LSP` output channel.

## Develop the extension

Build and install the extension from a checkout of the repository. From the repository root:

```bash
make vscode
```

This builds the extension, generates a wheelhouse for an available local Python, packages
`dist/stackemic-vscode.vsix`, installs it with `code --install-extension --force`, and opens the
repository. Set `PROJECT` to open another project:

```bash
make vscode PROJECT=/absolute/path/to/your/stackemic-project
```

The editor end-to-end suite, `npm run test:e2e` in `packages/apps/vscode`, starts an isolated
code-server for each fixture project, installs the packaged VSIX, and checks the semantic tokens,
inlay hints, hovers, and diagnostics in headless Chromium. Build the VSIX first with
`npm run package:vsix`. The suite reads these variables:

- `STACKEMIC_E2E_CODE_SERVER`: the code-server executable. The default is `code-server` on `PATH`.
- `STACKEMIC_E2E_BROWSER`: a Chromium executable, when Playwright's browser is not available.
- `STACKEMIC_E2E_PYTHON`: a Python with Stackemic installed, used as the fixture `.venv` interpreter.
  The default is the repository `.venv`.
- `STACKEMIC_E2E_VSIX`: the VSIX to test. The default is `dist/stackemic-vscode.vsix`.

`npm run test:e2e -- root-app` runs one scenario. Screenshots and probe results are written to
`e2e/.results`.
