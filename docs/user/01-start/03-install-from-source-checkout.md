# Install from a source checkout

Run your application on an unreleased Stackemic revision: it stays outside the source checkout and borrows its Python environment. Do this only when your package index does not have the change that you need. With released packages, follow [Install Stackemic](01-install.md).

```text
parent/
├── Stackemic/          the checkout: its .venv runs every command
└── setmyvibe/          required next to it (not on a package index)
consumer-parent/
└── quickstart/         your application
```

## Set up the checkout environment

With both checkouts in place, run:

```bash
cd /path/to/Stackemic
git rev-parse --verify HEAD   # record the revision that you test
uv sync --locked --extra dev --extra all
```

This installs every workspace package, with all adapters and plugins. The first run can take some minutes, because it also builds the native MCP relay (see [FastMCP](../08-adapters/03-fastmcp.md)).

## Create an application from the checkout

```bash
cd /path/to/consumer-parent
export STACKEMIC_SOURCE=/path/to/Stackemic
uv run --project "$STACKEMIC_SOURCE" python -c \
  "import stackemic; print(stackemic.__version__); print(stackemic.__file__)"
```

```text
0.3.0
/path/to/Stackemic/packages/stackemic/src/stackemic/__init__.py
```

The path must be inside your checkout. Then create the project:

```bash
uv run --project "$STACKEMIC_SOURCE" stackemic init "$PWD/quickstart" \
  --adapter starlette \
  --packs \
  --package-manager uv \
  --no-install \
  --yes
```

The output ends with:

```text
Stackemic project ready: /path/to/consumer-parent/quickstart
Create the first revision with: alembic revision --autogenerate -m "initial schema"
Install dependencies with: uv sync
Run with: uv run quickstart-serve
```

Keep `--no-install`, and do not run the suggested `uv sync`: it looks for released packages. The next section shows the form of the commands to use.

## Run every command through the checkout

```bash
cd quickstart
uv run --project "$STACKEMIC_SOURCE" --directory "$PWD" stackemic doctor
```

It ends with `All checks passed!`.

```bash
uv run --project "$STACKEMIC_SOURCE" --directory "$PWD" python -c \
  'import app; print(app.api.project_root)'
```

```text
/path/to/consumer-parent/quickstart
```

Where another page shows a public command, use this form instead:



| Public command | From a source checkout |
| --- | --- |
| `uv run <command>`, such as `uv run alembic ...` | `uv run --project "$STACKEMIC_SOURCE" --directory "$PWD" <command>` |
| `uv run <name>-serve` and other project scripts | The same form, after "Start the application" below |
| `uvx --from stackemic stackemic init ...` | `uv run --project "$STACKEMIC_SOURCE" stackemic init ... --no-install` |
| `uv add stackemic...`, `uv add --dev pytest`, `uv sync` | Skip it: the checkout environment has these packages |
| `stackemic-mcp --project-root ...` | `uv run --project "$STACKEMIC_SOURCE" stackemic-mcp --project-root ...` |



Do not point the dependencies in your `pyproject.toml` at local paths for a release test.

## Start the application

The scripts of your project, such as `quickstart-serve`, exist only after you install the project. Install it into the checkout environment, without its released dependencies:

| Package | Folder in the checkout | Tarball |
| --- | --- | --- |
| `@lunisticai/stackemic` | `packages/clients/typescript` | `lunisticai-stackemic-[0-9]*.tgz` |
| `@lunisticai/stackemic-webmcp` | `packages/adapters/webmcp/client/typescript` | `lunisticai-stackemic-webmcp-*.tgz` |
| `@lunisticai/stackemic-tanstack` | `packages/clients/plugins/tanstack` | `lunisticai-stackemic-tanstack-*.tgz` |

```bash
uv pip install --python "$STACKEMIC_SOURCE/.venv" --no-deps -e .
uv run --project "$STACKEMIC_SOURCE" --directory "$PWD" quickstart-serve
```

In a second terminal:

```bash
curl http://127.0.0.1:8000/_stackemic/health
```

```json
{"status":"ok","name":"quickstart","version":"unknown","activations":{},"sync_workers":{"limit":64,"active":0,"detached":0,"oldest_detached_seconds":null}}
```

The install also adds the `-mcp` and CLI scripts when your project has them. A `uv sync` in the checkout removes your application: install it again. Install it again also after you add an adapter.

## Install the global tools from the checkout

```bash
cd "$STACKEMIC_SOURCE"
uv run stackemic setup --source .
```

The DevTools and the VS Code extension need a build first. See "From a source checkout" in [Install, update, and uninstall the global tools](02-global-tools.md).

## Build the TypeScript client from the checkout

Use this instead of `npm install @lunisticai/stackemic`. You need Node.js `>=24.18 <25` and npm `>=11.5.1 <12`. `npm pack` builds the package and writes a local tarball; it publishes nothing.

```bash
export FRONTEND_ROOT=/path/to/frontend   # the folder of your package.json
mkdir -p "$FRONTEND_ROOT/.stackemic-packages"

cd "$STACKEMIC_SOURCE/packages/clients/typescript"
npm install
npm pack --pack-destination "$FRONTEND_ROOT/.stackemic-packages"

cd "$FRONTEND_ROOT"
npm install ./.stackemic-packages/lunisticai-stackemic-[0-9]*.tgz
```

The tarball gives the same imports as the public package, such as `@lunisticai/stackemic/vite`. It has no WebAssembly module: for the browser peer transport, run `npm run build:wasm` before `npm pack` (see [Generated JavaScript and TypeScript clients](../06-capabilities/10-generated-clients.md)).

## Add the TanStack Query or WebMCP package

Pack each one after the base package, from the same checkout.



| Package | Folder in the checkout | Install in `$FRONTEND_ROOT` |
| --- | --- | --- |
| `@lunisticai/stackemic-tanstack` | `packages/clients/plugins/tanstack` | `npm install ./.stackemic-packages/lunisticai-stackemic-tanstack-0.3.0.tgz @tanstack/react-query` |
| `@lunisticai/stackemic-webmcp` | `packages/adapters/webmcp/client/typescript` | `npm install ./.stackemic-packages/lunisticai-stackemic-webmcp-0.3.0.tgz` |



For example, for TanStack Query:

```bash
cd "$STACKEMIC_SOURCE/packages/clients/plugins/tanstack"
npm install
npm pack --pack-destination "$FRONTEND_ROOT/.stackemic-packages"

cd "$FRONTEND_ROOT"
npm install ./.stackemic-packages/lunisticai-stackemic-tanstack-*.tgz @tanstack/react-query
```

After a change in the checkout, pack again and install the new tarball.

## Fix a failed step



| You see | Why | Do this |
| --- | --- | --- |
| `Distribution not found at: file:///.../setmyvibe` | There is no `setmyvibe` checkout next to the Stackemic checkout | Put it there, then run the `uv sync --locked ...` command again |
| `Failed to spawn: quickstart-serve` | The application is not installed in the checkout environment | Run the `uv pip install` command of "Start the application" |
| `stackemic.__file__` is outside the checkout | The command ran in another environment | Add `--project "$STACKEMIC_SOURCE"` |
| TypeScript: `Property '#private' in type 'Query' refers to a different member` | A `file:` link or `npm link` loads a second copy of TanStack Query from the checkout | Install the tarball. A `paths` mapping in `tsconfig.json` does not fix it for Vite |



## Next step

- These commands prove one checkout revision only. When your index has the release, go back to the public commands: [Install Stackemic](01-install.md).
- To build the developer MCP server or the VS Code extension, see [Use developer tools](../06-capabilities/13-developer-tools.md).
