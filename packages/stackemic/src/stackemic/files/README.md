# `stackemic.files`

The application files API: a location name and a relative path, on every platform.

## Primary responsibilities
- Define `Files`, the configuration of the location folders and of the locations that a node network shares.
- Resolve each location to an absolute folder through `platformdirs`, the development project folder, `Files.root`, `Files.locations`, or `STACKEMIC_FILES_ROOT`.
- Validate every relative path with the same portable rules on POSIX and Windows.
- Provide `FilesAPI`, exposed as `app.files` and `self.files`, for write, read, open, exists, list, delete, adopt, and path.
- Keep the files of a tenant below `<location>/_tenants/<tenant>/`.
- Do all disk access in `disk.py`, with atomic replace and without following symbolic links.

## Design rule
Only `FilesAPI` writes below a location. Framework code that needs a folder calls `FilesAPI.framework_dir`, which returns `<location>/_stackemic/<name>`. Writes, deletes, and synchronized installs of the same path share one lock. The network file index and its synchronization live in `stackemic.runtime.network.files_sync`.
