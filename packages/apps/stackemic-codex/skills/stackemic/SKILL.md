---
name: stackemic
description: Use when Codex edits or reviews Stackemic Python applications and needs Stackemic diagnostics from the post-tool hook.
---

# Stackemic

The Stackemic Codex plugin runs a `PostToolUse` hook after Python file edits and deletions. It accepts free-form `apply_patch` payloads and structured edit payloads, resolves the edited files' nearest Git worktree, partitions one mutation by owning Stackemic application, and reconciles each partition with its own metadata snapshot. A plugin owns an independent application when its nearest `plugin.json` contains a valid `stackemic_orbit` mapping.

The hook emits diagnostics for Stackemic analyzer errors, warnings, and info messages. Treat source diagnostics as authoritative. Metadata-backed model, route, method-state, and imported-primary diagnostics are emitted only from a valid, current snapshot that belongs to the application. With no metadata source configured, the hook runs source-only without a metadata error. A configured metadata trust failure is reported once for the application partition instead of cascading into derivative missing-model or missing-route findings.

The hook does not enumerate the global artifact cache. If the worktree application needs explicit metadata loading, set these environment variables before starting Codex:

- `STACKEMIC_METADATA_MODULE`
- `STACKEMIC_METADATA_SYMBOL`
- `STACKEMIC_METADATA_IMPORT_PATHS`
- `STACKEMIC_METADATA_TIMEOUT_MS`
- `STACKEMIC_METADATA_ARTIFACTS_PATH`

`STACKEMIC_METADATA_IMPORT_PATHS` is an operating-system path-separator list.
Plugin-owned applications declare `module`, optional `symbol` (default
`orbit`), optional `import_paths` list, and `artifacts_path` under `plugin.json`
`stackemic_orbit`; they do not inherit the worktree metadata source. Unknown
manifest keys are invalid.

Do not call the VS Code extension or pygls from Codex. The hook uses `stackemic.tooling.analysis` directly. It analyzes every changed Python file so local re-export and indirect-import modules cannot bypass diagnostics.
