# stackemic.tooling.analysis

Reusable semantic analyzer for Stackemic-aware tooling.

- parses Python source into source range facts
- emits normalized `StackemicDiagnostic` objects
- computes endpoint, route, model, stack, plugin, and template facts
- discovers the nearest Git worktree and owning Stackemic application for every source path
- partitions multi-file analysis by application and resolves one metadata snapshot per partition
- caches each immutable metadata resolution until explicit analyzer invalidation
- reads runtime metadata through an application-scoped metadata resolver
- resolves import roots from explicit paths, application `src`, and the application-root `pyproject.toml` without a recursive workspace walk
- builds canonical method contracts that power diagnostics, hovers, inlay hints, semantic tokens, signature help, and code actions
- classifies each authored method as an HTTP endpoint, private method, `@watch`, `@job`, or `@network` method (`method_kinds.py`) and reports method-kind errors (`rules_method_kind.py`)

This package has no dependency on language-server/VSCode-specific protocols. LSP and VS Code consumers are transport-only wrappers around analyzer DTOs.

## Application ownership

The Git worktree is the default application root. A plugin becomes its own application when the nearest ancestor `plugin.json` declares `stackemic_orbit`:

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

`module` is required. `symbol` defaults to `orbit`. Relative `import_paths` and `artifacts_path` values are resolved from the directory containing `plugin.json`; `import_paths` defaults to `["src"]` when that directory exists, otherwise to the plugin root. Unknown manifest keys are rejected.

The plugin declaration is authoritative. Plugin-owned files never fall back to metadata configured for the worktree application. An invalid declaration produces `STACKEMIC_APPLICATION_MANIFEST_INVALID`.

## Metadata trust

Metadata-backed reconciliation runs only for a valid snapshot that belongs to the analyzed application. Artifact age is not a validity signal; source-to-metadata structure provides exact model and route diagnostics after edits. When neither artifacts nor a metadata module are configured, analysis runs in source-only mode without a metadata diagnostic. A configured source that is unavailable, invalid, or application-mismatched produces one resolution diagnostic for the application partition:

- `STACKEMIC_METADATA_SOURCE_MISSING`
- `STACKEMIC_METADATA_TIMEOUT`
- `STACKEMIC_METADATA_WORKER_UNAVAILABLE`
- `STACKEMIC_METADATA_CONFIG_INVALID`
- `STACKEMIC_METADATA_ARTIFACT_INVALID`
- `STACKEMIC_METADATA_APPLICATION_MISMATCH`

Source-only rules such as endpoint signature and model declaration validation continue to run. Derivative model, route, method-state, and imported-primary diagnostics are suppressed because they cannot be authoritative without trusted metadata.

Live metadata loading uses a 10-second default deadline. A timeout or failure to
start the metadata worker is transient `unavailable` state, not an invalid
application import. Valid artifacts are resolved before a live import and
therefore remain the preferred last-known snapshot when present.

Artifact cache lookup requires `metadata_artifacts_path` or `application_id`.
The analyzer never enumerates the global Stackemic cache to guess application
identity.

Metadata resolution is immutable for one analyzer generation. Call
`ProjectAnalyzer.invalidate_metadata()` or `RepositoryAnalyzer.clear()` after
an explicit refresh request. Source edits do not scan all runtime cache
directories or start the metadata worker again.
