# `stackemic.tooling`

Operational and developer tooling for Stackemic projects.

## Modules
- `cli.py`
  - main `stackemic` command surface
  - report/doctor/catalog/router/openapi/model catalog generation
  - router/openapi/model catalog generation
  - client generation orchestration
  - freeze + migration integration
- `commands/`
  - command-domain handlers (catalog package + router/openapi/freeze/migrate/report/run)
  - package init is metadata-only (no eager fan-out imports)
- `project.py`
  - runs application commands of the global `stackemic` command in the project environment
    (`uv run --project`), from the console entry only
- `terminal.py`
  - the one rule that decides when `setup`, `update`, `uninstall`, and `init` may prompt
    (terminal check, `CI`, `STACKEMIC_NO_INPUT`, agent variables)
- `dev/`
  - runtime inspection helpers + live cache refresh
- `testing/`
  - test app/client/seeding utilities
- `migrations/`
  - application upgrade, candidate upgrade, and runtime fence; the
    Alembic integration itself lives in `stackemic.databases.migrations`
- `freeze/`
  - freeze artifact loading and freeze-spec diff machinery
- `analysis/`
  - editor-safe static AST analysis for models, routes, plugins, and stack composition
  - diagnostics, completions, hovers, code actions
  - optional isolated runtime fact resolver

## Design rule
Tooling is opt-in operational support; runtime request handling remains in `runtime/`, `core/`, and `adapters/`.

## Doctor usage
- `stackemic doctor`
  - checks local Stackemic install/runtime prerequisites

## Scaffold contract
- `stackemic generate` emits persisted `BaseModel` scaffolds that inherit the default UUID identity and timestamps unless the user chooses a custom identity strategy.
- `stackemic-lsp` exposes the analysis stack over LSP.
