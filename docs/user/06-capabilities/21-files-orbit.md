# List workspace files

The `Files` Orbit lists the files and the folders of a workspace. In a Git repository it leaves out what
Git ignores. `stackemic` installs it. It works when you pass it.

To store files that users upload, see [Files](16-files.md).

## List files from an endpoint

```python title="app.py"
from collections import Counter
from pathlib import PurePosixPath

from stackemic import GET, BaseModel, Stack, Stackemic
from stackemic.databases import SQLite
from stackemic.orbits.files import Files

class Workspace(Stack(BaseModel)):
    """Describe the files of the workspace."""

    __route__ = "workspace"

    @GET("sources")
    async def sources(self, folder: str = ".") -> list[str]:
        """List the files of a folder, without the installed packages."""
        return list(await self.ctx.orbits.files.files(folder, skip=["node_modules"]))

    @GET("types")
    async def types(self) -> dict[str, int]:
        """Count the files of each type."""
        files = await self.ctx.orbits.files.files(skip=["node_modules"])
        return dict(Counter(PurePosixPath(file).suffix for file in files))

api = Stackemic("workspace", stacks=[Workspace], orbits=[Files], database=SQLite)
```

```text
project_root/                     sources(folder="web") ─▶ ['web/app.ts']
├── readme.md                     types()               ─▶ {'.py': 1, '.md': 1, '.ts': 1}
├── api/app.py
└── web/
    ├── app.ts
    └── node_modules/lib/index.js
```

`examples/files_orbit.py` runs this application without user accounts. By default, an endpoint needs a signed-in user.

## Choose the list



| Call | For `web` in the folder above, with `skip=["node_modules"]` |
| --- | --- |
| `files("web")` | `("web/app.ts",)` |
| `directories("web")` | `("web",)` |
| `file_map("web")` | `{"web": ("web/app.ts",)}` |



- `include_hidden=True` also lists names that start with a dot.
- `skip` leaves out files and folders by name.
- A folder without a file, at any depth, is not in the list.
- `within(scope)` limits the list to a `PathScope`.

## Know which files count



| The workspace | A file is listed when |
| --- | --- |
| Is in a Git repository | It is tracked, or it is new and not ignored. |
| Is not in a repository, or its repository ignores the whole workspace | It exists. |



A failure of Git, or a folder that cannot be read, raises an error. It never gives a shorter list. A
folder outside the workspace raises `FileScopeError`, status 403.

## Publish endpoints or use a script

`Files(endpoints=True)` publishes `GET /files` and `GET /files/directories`.

```python title="count.py"
from stackemic.orbits.files import SyncFileClient

print(len(SyncFileClient(".").files()))
```
