# CLI Commands

`stackemic.tooling.commands` contains command-focused handlers used by the CLI.

Modules are split by command domain:

- `router.py`: endpoint and router artifact commands.
- `openapi.py`: OpenAPI emission commands.
- `freeze.py`: freeze artifact commands.
- `migrate.py`: the `stackemic migrate` command. It is a thin command over Alembic. Its
  subcommands are `init` (writes the Alembic project files), `upgrade` (backup, runtime fence, and
  `alembic upgrade heads`), and `reset` (development only). Each one prints the Alembic command that
  it runs. `--json` prints the receipt. Revisions, checks, and stamps use the `alembic` command.
- `run_loader.py`: `load_stackemic_instance(app_path)` imports the application target and returns
  its Stackemic instance. It follows middleware wrappers through `app` until it finds
  `state.stackemic_instance`.
- `report.py`: runtime stats/report commands.
- `loader.py`: loader and stack/module import helpers.
- `catalog/`: package for catalog/export helpers (`command.py`, `discovery.py`, `render.py`, `openapi.py`).
- `generate.py`: code-generation command helpers.
- `init.py`: interactive and automated project initialization.
- `init_wizard.py`: the styled `stackemic init` wizard (numbered steps, Esc back; only the
  project name is typed). Without `rich` and `questionary`, `init.py` asks plain questions.
- `mcp.py`: installed MCP client serve/config helpers.
- `run.py`: local server run helper.
- `validate.py`: DB-vs-freeze validation command + helper.
