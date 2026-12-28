# Stackemic examples

Every example runs from a checkout of this repository.

## Single files

Install the workspace once, then run a file from the repository root:

```bash
uv sync --extra dev --extra all
uv run python examples/quickstart.py
```

| File | What it shows |
| --- | --- |
| `quickstart.py` | Define one stack, start the application, then create, list, and filter users over HTTP. |
| `session_collections.py` | Create many rows in one transaction. A refused row rolls back the whole collection. |
| `constellation_direct_access.py` | Write an article, change it, read its versions with `articles.versions.history(...)`, restore one, then do the same over HTTP. |
| `constellation_showcase.py` | Publish releases of a project, then read `projects.releases` and `projects.history`. A refused release leaves no history event. |
| `vector_search_lancedb.py` | Search SQL documents by meaning, in batches, and by approximate spelling, with isolated workspaces. |
| `embedded_columns_lancedb.py` | Insert, update, and delete SQL rows, and see durable jobs keep the LanceDB index equal to them. |
| `git_orbit.py` | The packaged `Git` Orbit: commit a note, read its history and its earlier text. |
| `commands_orbit.py` | The packaged `Commands` Orbit: run a program under a policy that refuses a shell. |
| `files_orbit.py` | The packaged `Files` Orbit: list and count the files of a workspace. |
| `projects_orbit.py` | The packaged `Projects` Orbit with `Files`: list what each project of a folder owns. |

Each file prints its results. The top of the file says what to look for, and `main()` at the
bottom uses the application.

## Projects

Each project has the layout that `stackemic init --layout src` writes: `app.py` in
`src/<package>/`, one folder for each domain in `domains/`, and the schema revisions in
`migrations/versions/`. A project that publishes a CLI or an MCP server also has `cli.py` or
`mcp.py` next to `app.py`.

| Folder | What it shows |
| --- | --- |
| [`minimal_app/`](minimal_app/README.md) | One stack over HTTP, and a typed Vite frontend that calls the generated client. |
| [`project_tracker/`](project_tracker/README.md) | The tutorial application: hybrid stack, comments, reporting Orbit, and plugin, on HTTP, CLI, and MCP. |
| [`mcp_cli_entrypoints/`](mcp_cli_entrypoints/README.md) | One endpoint selection, with public names, shared by a CLI and an MCP server. |
| [`production_baseline/`](production_baseline/README.md) | The application of the repository container: verified schema, telemetry, and token access. |

Install and run a project from its own folder:

```bash
cd examples/project_tracker
uv sync
uv run tracker-serve
```

`[tool.uv.sources]` in each `pyproject.toml` points to the packages of this checkout. Remove that
table when you copy a project out of the repository.

A development start applies the revisions of the project. After you change a model, write the next
revision, read it, and commit it:

```bash
uv run alembic revision --autogenerate -m "<change>"
```

## Rules that the examples follow

- Models use `Mapped` and `mapped_column` from `stackemic.schema`.
- Endpoints declare `self` first, have a docstring, and use `Session` from `stackemic`.
- Root verbs are methods named `get`, `post`, `put`, `patch`, or `delete`.
- One managed endpoint calls another with `Model.method(self, ...)`. Only the first call commits.
- A missing row raises `NotFoundError`.
- `Stackemic(...)` receives `database=SQLite(...)`. No example creates an engine or a session.
