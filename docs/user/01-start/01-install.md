# Install Stackemic

`stackemic init` turns an empty directory into a working application project. This page creates a
Starlette HTTP application with a SQLite database, runs it, and calls it.

## What you need



| Tool | Version | Needed for |
| --- | --- | --- |
| Python | 3.11 or newer | Every project |
| [`uv`](https://docs.astral.sh/uv/getting-started/installation/) | any recent release | `uvx` runs the initializer; `uv` manages the project |
| Node.js and npm | `>=24.18 <25` and `>=11.5.1 <12` | Only the TypeScript client (`--typescript`) |



## Create a project

Run this in the parent directory of the new project:

```bash
uvx --from stackemic stackemic init quickstart \
  --adapter starlette \
  --packs \
  --package-manager uv \
  --yes
cd quickstart
```

`uvx --from stackemic` runs the tool and installs nothing globally. A pack is a named group of
adapters and plugins; `--packs` with no value picks none. `--yes` asks no question. `init` installs the
dependencies, runs `stackemic doctor`, and ends with:

```text
Create the first revision with: alembic revision --autogenerate -m "initial schema"
Run with: uv run quickstart-serve
```

## Run it and call it

The generated `app.py` has one `Item` stack with two endpoints, `create` and `list`. Both refuse
every call until you say who may call them. For local work, add the last line:

```python title="app.py (the end of the file)"
api = Stackemic(
    "quickstart",
    stacks=[Item],
    database=SQLite("app.db"),
    access=access,
    adapters=[
        StarletteAdapter(),
    ],
    prefix="/api",
    mode="dev",
    policy_defaults={"auth": {"enabled": False, "required": False}},  # add: local only
)

app = api.app
```

Start the server, then call it from a second terminal:

```bash
uv run quickstart-serve        # 127.0.0.1:8000; change with --host and --port
```

```bash
curl -X POST http://127.0.0.1:8000/api/items/create \
  -H 'content-type: application/json' -d '{"title":"Hello"}'
curl http://127.0.0.1:8000/api/items/list
```

```json
{"title":"Hello","id":"ff3a22c5-b7f8-4e1f-b49b-2014de53452f","created_at":"2026-12-23T15:10:55.466149","updated_at":"2026-12-23T15:10:55.466155"}
[{"title":"Hello","id":"ff3a22c5-b7f8-4e1f-b49b-2014de53452f","created_at":"2026-12-23T15:10:55.466149","updated_at":"2026-12-23T15:10:55.466155"}]
```

Press Ctrl-C to stop serving, and start again after you edit the code. The application runtime stays
in the background; `uv run stackemic runtime stop quickstart` stops it.

Without the added line, each call answers `403`:

```json
{"detail":{"code":"permission_denied","message":"Authentication required","http_method":"GET","route":"/api/items/list","method":"list"}}
```



| To open | Write |
| --- | --- |
| Every route, on your machine only | the `policy_defaults` line above |
| One public route | `@GET(auth=False)` on the method |
| Routes to signed-in users | the auth plugin, [Auth](../07-plugins/02-auth.md) |



`access.py` declares the permissions `items.read` and `items.write`. No generated route requires
them yet; see [Policies](../06-capabilities/06-request-policies.md).

## Check the installation

```bash
uv run python -c "import stackemic; print(stackemic.__version__)"
uv run stackemic doctor
```

```text
0.3.0
Stackemic Doctor
========================================

[OK] Stackemic installed (version: 0.3.0)
[OK] SQLAlchemy installed (version: 2.1.8)

========================================
Checks passed: 2
All checks passed!
```

`doctor` checks that Stackemic and SQLAlchemy import. It does not call your application.



| `doctor` option | Effect |
| --- | --- |
| `--distributions` | Also checks that the installed official Stackemic packages have compatible versions |
| `--verbose`, `-v` | Accepted; adds only an empty line |



The exit code is `1` when `doctor` finds an issue, else `0`.

## What `init` created

```text
quickstart/
├── .gitignore               keeps .venv, caches and *.db out of Git
├── README.md                the choices, the run and revision commands
├── access.py                permissions and roles, used by app.py
├── app.py                   Stackemic(...), SQLite, the Item stack
├── pyproject.toml           dependencies and the quickstart-serve script
├── alembic.ini              Alembic configuration
└── migrations/
    ├── env.py               loads app:api for the alembic command
    ├── script.py.mako       template of a revision file
    └── versions/.gitkeep    your revisions go here
```

A development start builds the tables from the models. Before the first deployment, write a
revision with the command that `init` printed ([Schema Lifecycle](../09-operate/05-schema-lifecycle.md)).

`alembic.ini` and `migrations/` configure the standard `alembic` command
([Migrations and Recovery](../09-operate/04-migrations-and-recovery.md)).

The `cli` adapter adds `cli.py`, and `fastmcp` adds `mcp.py`. `--layout src` puts the code in one
package, which larger applications use ([Application Architecture](../05-composition/09-app-architecture.md)):

```text
quickstart/
├── pyproject.toml, README.md, alembic.ini, migrations/, .gitignore
└── src/quickstart/
    ├── __init__.py
    ├── access.py, app.py                 (cli.py, mcp.py with those adapters)
    └── domains/
        ├── __init__.py
        └── items/__init__.py, stack.py   the Item stack
```

## Answer questions instead of passing flags

Run `uvx --from stackemic stackemic init quickstart` without `--yes`. Each step is one screen:
Enter goes forward, Esc goes back, and your answers stay.



| Step | You choose |
| --- | --- |
| 1 Project | The name, filled from the folder name; the only typed answer |
| 2 HTTP adapter | `Starlette` (default) or `FastAPI` |
| 3 Packs | Groups that preselect steps 4 and 5 |
| 4 Adapters | More adapters; the primary adapter is locked |
| 5 Plugins | Optional plugins; the seven base plugins are locked |
| 6 Install | `uv` or `pip`, install now or not, TypeScript client or not |
| 7 Plan | The files and commands, then Create the project, Back, or Cancel |



A flag skips its step. Without the `rich` and `questionary` packages, `init` asks in plain text.
Scripts and agents pass `--yes`; without it, a run that nobody can answer exits with code `2`
([Install, update, and uninstall the global tools](02-global-tools.md)). The language server, developer MCP server and DevTools
come from `stackemic setup`, not from `init`.

## Choose adapters and plugins

With `--yes`, a run without `--packs`,
`--adapters` and `--plugins` gets the recommended packs. With any of them, the project gets exactly
their union.



| Pack id | Adapters | Plugins | Recommended |
| --- | --- | --- | --- |
| `web-api` | `starlette`, `swagger` | | yes |
| `agents` | `fastmcp`, `webmcp` | | yes |
| `terminal` | `cli` | | yes |
| `fastapi` | `fastapi`, `swagger` | | instead of `web-api` with `--adapter fastapi` |
| `search` | `lancedb` | | no |
| `security` | | `auth`, `idempotency` | no |
| `operations` | | `caching`, `telemetry` | no |
| `peer-network` | `iroh` | | no |



`init` adds the dependency for each choice, but it writes only some of them into `app.py`:



| Choice | In `app.py` |
| --- | --- |
| The primary `--adapter`: `starlette` or `fastapi` | registered |
| `cli`, `fastmcp`, `swagger` | registered |
| `webmcp`, `lancedb`, `sqlite-vectors`, `iroh`, the other HTTP adapter | dependency only: register it yourself |
| `auth`, `caching`, `idempotency`, `telemetry` | dependency only: register it yourself |



The plugins `audit`, `events`, `logging`, `middleware`, `ratelimit`, `soft-delete` and `timestamps`
always come with `stackemic`. To register an output, see
[Publish endpoints through adapters](../03-guides/02-publish-endpoints.md).

The `search` pack installs LanceDB. Where LanceDB has no wheel, such as a Mac with an Intel
processor, use `sqlite-vectors` ([SQLite vectors](../08-adapters/09-sqlite-vectors.md)). An embedding
provider is not an `init` choice: add its extra ([Embed text](../06-capabilities/18-embeddings.md)).

To install the CLI or MCP script of a project as a uv tool, run `stackemic trust add .` and then
`stackemic tool install .` ([Adapter output contracts](../10-reference/14-adapter-outputs.md)).

To give the MCP servers of the project or of the installed app to your coding agents, run
`stackemic mcp setup`, in the project folder or with the app name
([Adapter output contracts](../10-reference/14-adapter-outputs.md)).

## All `init` options



| Option | Values | Default | Effect |
| --- | --- | --- | --- |
| `path` | directory | `.` | Where the project goes; an existing directory gets no installs |
| `--name` | text | directory name | Project name, turned into lowercase with hyphens |
| `--adapter` | `starlette`, `fastapi` | `starlette` | Primary HTTP adapter |
| `--layout` | `flat`, `src` | `flat` | Modules at the root, or one package in `src/` |
| `--packs` | pack ids | recommended packs | Packs to add |
| `--adapters` | `starlette`, `fastapi`, `cli`, `fastmcp`, `swagger`, `webmcp`, `lancedb`, `sqlite-vectors`, `iroh` | from packs | More adapters |
| `--plugins` | `auth`, `caching`, `idempotency`, `telemetry` | from packs | Plugins |
| `--typescript`, `--no-typescript` | flag | no | Add `@stackemic/typescript` ([Generated JavaScript and TypeScript clients](../06-capabilities/10-generated-clients.md)) |
| `--upgrade-typescript` | flag | off | Approve the update of an outdated TypeScript client dependency |
| `--package-manager` | `uv`, `pip` | `uv` if on `PATH` | Installer; `pip` uses a `.venv` in the project |
| `--no-install` | flag | off | Create files only; `init` prints the install commands |
| `--dry-run` | flag | off | Print the files and commands, write nothing |
| `--yes` | flag | off | No prompts |



`init` installs only into a directory that it creates.

## When `init` stops



| You see | Why | Do this |
| --- | --- | --- |
| `Refusing to overwrite changed project files:` and paths, exit `1` | A file that `init` writes has other content | Keep your file, or move it and run again |
| `Skipped installs: the target directory existed before init.` | The directory is not new; the files are written | Run `uv sync` |
| `Interactive input is unavailable (CLAUDECODE is set). Pass --yes for automation.`, exit `2` | Nobody can answer; the reason varies | Pass `--yes` and the flags |
| `Setup cancelled. Nothing was created.`, exit `2` | You cancelled the wizard | Run again |
| `Setup cancelled.`, exit `1` | You answered no to a plain-text prompt | Run again |
| `Input ended. Setup cancelled.`, exit `2` | A plain-text prompt got no more input, such as Ctrl-D | Run again |
| `An outdated TypeScript client dependency requires --upgrade-typescript.`, exit `1` | `package.json` has an older client | Add `--upgrade-typescript` |
| `uv is required for selected installation.`, exit `1` | `uv` is not on `PATH` | Install `uv`, or pass `--no-install` |
| `node is required for web tools.` or `Unsupported node`, the same for `npm`, exit `1` | `--typescript` with a missing or unsupported version | Install the versions of the first table |
| `Conflicting TypeScript client configuration:`, exit `1` | `package.json` or `node_modules` is malformed, contradictory, or a symlink | Fix what the message names |
| `Command failed (<code>):` and the command | An install step or `doctor` failed; the files stay | Fix the cause, then run that command |
| `Project name must contain a letter or number.`, exit `1` | The name has neither | Pass `--name` |
| `The project name must start with a letter for --layout src` | The name is also the package name | Choose another `--name` |



## Work from a source checkout

To use a change that no release has yet, follow
[Install from a source checkout](03-install-from-source-checkout.md). It replaces the public commands above.

## Free-threaded Python (experimental)

> **Experimental.** You can use this feature, but its interface and its behavior can change in any
> release. Read the release notes before you upgrade.

On CPython 3.14t with the GIL off, synchronous handlers run in parallel on several cores.



| Part | On 3.14t |
| --- | --- |
| Core, Starlette, FastAPI, Swagger | Supported |
| CLI, FastMCP, auth, caching, idempotency | Supported |
| LanceDB, telemetry (`grpcio`) | Do not install: no free-threaded wheel |
| SQLite vector backend, WebMCP, iroh, local embedding models | Not tested |



The startup report warns when an imported package turns the GIL on
([Runtime Tools and DevTools](../09-operate/09-runtime-tools.md)). SQLite has one writer at a time, so parallel writes
can answer `503 database_busy`: retry them. For threads that your code starts, see
[Endpoint Context](../04-basics/07-endpoint-context.md).

## Next step

Open [Build your first application: the task tracker](../02-tutorial/01-first-app.md). It creates a second project, `tracker`, and grows
it through the whole tutorial.
