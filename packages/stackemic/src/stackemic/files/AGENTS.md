<!-- docsdoc:codebase-links:start -->
## DocsDoc codebase guidance

Read a file below only when your task needs its guidance.

- `.docsdoc/codebase/user/06-capabilities/16-files.md`
<!-- docsdoc:codebase-links:end -->

<notes.files-agent-notes.root>

# Agent notes for files

Only `FilesAPI` writes below a location. Library code that needs a folder calls `FilesAPI.path` or `FilesAPI.framework_dir`; it never builds paths from `platformdirs` itself. `framework_dir(location, name)` returns `<location>/_stackemic/<name>`, accepts only application locations, and is for framework code (the default LanceDB database lives in `<data>/_stackemic/lancedb`).

`_stackemic` and `_tenants` are reserved first segments; `relative_parts` rejects them for callers, and only the framework creates them.

Tenant names go through `normalize_tenant` (1 to 256 characters, not `.` or `..`, no `/`, `\`, or control characters). `tenant_parts` also requires one path segment and refuses `:`.

All disk access goes through `stackemic.files.disk`. Do not add a second code path that opens a file below a location.

The row ID is the SHA-256 of `"<location>\0<tenant or ''>\0<path>"` (`file_row_id`). The table is `_stackemic_files`.

`FileSync` writes rows with `insert_row` and `update_row` from `stackemic.runtime.state_rows`, in a boundary session of the network runtime, and it installs and removes files through `FilesAPI.install` and `FilesAPI.uninstall`, which hold the same per-path lock as `write` and `delete`.

`FileSync.reconcile` runs the Start step; it never removes rows.

</notes.files-agent-notes.root>
