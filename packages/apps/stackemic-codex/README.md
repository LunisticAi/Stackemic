# Stackemic Codex Plugin

This plugin runs Stackemic analyzer diagnostics after Codex edits Python files.

## Contents

- `.codex-plugin/plugin.json`: plugin manifest.
- `hooks/hooks.json`: `PostToolUse` lifecycle hook.
- `skills/stackemic/SKILL.md`: Codex guidance for Stackemic diagnostics.

## Hook Behavior

The hook runs after `apply_patch`, `Write`, `Edit`, and `MultiEdit` style tools. It accepts Codex's free-form `apply_patch` payload and structured edit payloads, extracts changed and deleted Python paths, resolves their nearest Git worktree, partitions them by owning Stackemic application, and returns a Codex blocking hook response when diagnostics are present. Linked worktrees are supported when `.git` is a worktree pointer file.

Each application partition gets its own metadata snapshot. Generated models and routes are reconciled only against their owning source modules, so a multi-file or multi-application repository does not produce sibling-application “missing from source” errors. Imported Stack primaries, asynchronous endpoints, and Orbit modules participate in the same analysis.

The hook command is:

```bash
uv run --no-sync python -I -m stackemic.tooling.agent_hook codex-post-tool-use
```

Codex runs hook commands from the session working directory, but that directory is not treated as the application root when an edited file belongs to a nested or linked worktree. The active `uv` environment must already contain `stackemic`; `--no-sync` prevents hook execution from changing the environment or contacting package indexes. Every changed Python file is sent to the analyzer. This includes application modules that import Stackemic models or decorators through local modules instead of importing the `stackemic` package directly.

## Metadata Configuration

The analyzer does not enumerate the global Stackemic runtime cache. Configure an exact artifact directory or live metadata module when source-only analysis is not sufficient:

```bash
export STACKEMIC_METADATA_MODULE=app
export STACKEMIC_METADATA_SYMBOL=app
export STACKEMIC_METADATA_IMPORT_PATHS=src
export STACKEMIC_METADATA_ARTIFACTS_PATH=.stackemic/artifacts
```

`STACKEMIC_METADATA_IMPORT_PATHS` is an operating-system path-separator list of
import roots. `STACKEMIC_METADATA_ARTIFACTS_PATH` must point to the artifact
directory that contains `stackemic.artifacts.json`.

These environment variables configure the worktree application. A plugin-owned Orbit declares its metadata source in the nearest `plugin.json`:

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

Plugin metadata does not fall back to the host application settings. Unknown
manifest keys are rejected. With no host metadata source configured, the hook
runs source-only checks and does not block on missing
metadata. Artifact creation time does not determine metadata validity. The
analyzer reconciles source and artifact structure so an edit can still use
imported model fields from the latest configured artifact while reporting exact
model or route differences. If an explicitly configured source is unavailable,
invalid, or belongs to another application, the hook reports only the metadata
resolution failure plus independent source diagnostics; derivative model and
route errors are suppressed.

After publishing a new plugin snapshot, refresh the configured marketplace and reinstall the plugin so Codex copies the new manifest version. Verify that the installed version matches `.codex-plugin/plugin.json`; an older installed version continues to run its bundled hook configuration.

## Local Validation

```bash
uv run --package stackemic pytest packages/stackemic/tests/unit/test_codex_hook.py packages/stackemic/tests/unit/test_codex_plugin_contract.py
```
