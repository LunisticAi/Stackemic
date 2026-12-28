# Files

Keep uploads, reports, exports, and caches without hard-coded paths. You name a
location, such as `data` or `cache`, and a relative path inside it. Use
`self.files` in a stack method and `api.files` on the `Stackemic` instance.

## Save a file and download it

The example needs `uv add 'stackemic[starlette]'` and `uv add --dev httpx`.

```python title="app.py"
from stackemic import GET, POST, BaseModel, DownloadFile, Stack, Stackemic
from stackemic.databases import SQLite

class Report(Stack(BaseModel)):
    __tablename__ = "reports"

    @POST("save")
    async def save(self, name: str, body: str):
        info = await self.files.write("data", f"reports/{name}.txt", body)
        return {"path": info.path, "size": info.size, "sha256": info.sha256}

    @GET("download")
    async def download(self, name: str) -> DownloadFile:
        return DownloadFile.from_path(self.files.path("data", f"reports/{name}.txt"))

api = Stackemic(
    "reports",
    stacks=[Report],
    database=SQLite(),
    prefix="/api",
    mode="dev",
    schema_management={"mode": "bootstrap"},
    policy_defaults={"auth": {"enabled": False, "required": False}},  # local demo only
)
app = api.app
```

```python title="try_it.py"
import json

from stackemic.tooling.testing.helpers import LifespanTestClient

from app import app

with LifespanTestClient(app) as client:
    saved = client.post("/api/reports/save", json={"name": "q1", "body": "hello"})
    print(saved.status_code, json.dumps(saved.json(), indent=2))
    loaded = client.get("/api/reports/download?name=q1")
    print(loaded.status_code, loaded.text)
```

```text
201 {
  "path": "reports/q1.txt",
  "size": 5,
  "sha256": "2cf24dba5fb0a30e26e83b2ac5b9e29e1b161e5c1fa7425e73043362938b9824"
}
200 hello
```

No setup is needed: in `dev` mode, the file is
`.stackemic/files/data/reports/q1.txt` in your project. `self.files.path(...)`
gives the absolute path and creates nothing.

`DownloadFile` options and byte ranges are
in [File Uploads](03-file-uploads.md).

## Read, list, and delete files

Add these imports and methods to `app.py`:

```python
from stackemic.errors import NotFoundError, ValidationError
from stackemic.files import FilePathError

class Report(Stack(BaseModel)):  # keep __tablename__, save, and download
    @GET("all")
    async def all_reports(self):
        return await self.files.list("data", "reports")

    @GET("first-line")
    async def first_line(self, name: str):
        try:
            async with self.files.open("data", f"reports/{name}.txt") as handle:
                async for line in handle:
                    return line.decode().rstrip()
        except FileNotFoundError:
            raise NotFoundError("No such report") from None
        except FilePathError:
            raise ValidationError("Bad report name") from None

    @POST("remove")
    async def remove(self, name: str):
        return {"removed": await self.files.delete("data", f"reports/{name}.txt")}
```

```python
with LifespanTestClient(app) as client:
    for name in ["q1", "2026/q2"]:
        body = {"name": name, "body": "total: 42\nok"}
        print(client.post("/api/reports/save", json=body).json()["path"])
    print(client.get("/api/reports/all").json())
    print(client.get("/api/reports/first-line?name=q1").json())
    for name in ["nope", "a:b"]:
        r = client.get("/api/reports/first-line", params={"name": name})
        print(r.status_code, r.json()["detail"]["message"])
    print(client.post("/api/reports/remove", json={"name": "q1"}).json())
```

```text
reports/q1.txt
reports/2026/q2.txt
['reports/2026/q2.txt', 'reports/q1.txt']
total: 42
404 No such report
422 Bad report name
{'removed': True}
```

`/` in a name makes a subfolder. Without the two `except` clauses, both bad
requests answer 500.



| Method | Result |
| --- | --- |
| `await files.write(location, path, content)` | Writes `bytes`, a `str` (UTF-8), or a binary file object. Creates missing folders. Returns `FileInfo(location, path, size, sha256)`. |
| `await files.read(location, path)` | The bytes. |
| `files.open(location, path)` | Async context manager with a read-only async binary file, for large files. |
| `await files.exists(location, path)` | `True` when the path exists. A folder counts. |
| `await files.list(location, prefix="", recursive=True)` | Tuple of file paths below `prefix`, sorted. `recursive=False` lists only direct files. Names that start with `.` are left out. |
| `await files.delete(location, path)` | Removes the file. `True` when it existed. |
| `await files.adopt(location, path)` | Records a file that is already on disk, without changing it. Returns `FileInfo`. |
| `files.path(location, path)` | Absolute `Path`, for a library that needs one. Creates nothing. |
| `files.locations()` | Mapping of each location name to its absolute folder. |



`read`, `open`, and `adopt` raise `FileNotFoundError` for a missing file. A write
replaces the target in one step, so a reader never sees half a file:

```text
content ──▶ staging file in the same folder ──▶ flush to disk ──▶ replace
```

## Choose where files live



| Location | Use it for |
| --- | --- |
| `data` | Files that users depend on. |
| `roaming` | User data that follows the user between machines, where the platform supports it. |
| `config` | Configuration files that the application writes. |
| `state` | Rebuildable state that you prefer to keep, such as history. |
| `cache` | Files that you can always recreate. |
| `logs` | Log files. |
| `runtime` | Sockets and PID files that live as long as the process. |
| `temp` | Short-lived scratch files. |
| `project` | The project root itself. |
| `site_data`, `site_config`, `site_cache` | Folders for all users of the machine. Read-only. |
| `documents`, `downloads`, `desktop`, `pictures`, `videos`, `music` | The current user's folders, with no application folder. |



The locations from `data` to `temp` are application locations. Each gets its own
folder, from the first rule that applies:

```text
1  Files(locations={"data": "/srv/app/data"})  ──▶  that folder
2  Files(root="/srv/app")                      ──▶  <root>/<location>
3  STACKEMIC_FILES_ROOT=/srv/app               ──▶  <value>/<location>
4  dev mode                        ──▶  <project>/.stackemic/files/<location>
5  otherwise           ──▶  platform folder of the application/<location>
```

Rule 5 uses `platformdirs` with the project key as the application name; `temp`
is below the system temporary folder. `project`, site, and user locations always
use their own folders.

To set folders, pass `files=` to `Stackemic(...)` in `app.py` (import `Files`
from `stackemic`):

```python
    files=Files(
        root="/srv/reports",
        locations={"cache": "/var/cache/reports"},
    ),
```



| `Files` argument | Default | Accepts |
| --- | --- | --- |
| `root` | `None` | An absolute path. |
| `locations` | `{}` | Application location names with absolute paths. |
| `network` | `{}` | Network scopes; see [Share files](#share-files-on-a-node-network). |



To react to changes, use `Folder(path, location="data")` in `@watch` or `watcher=`:
[Route Watcher](14-route-watcher.md).

## Choose a valid path

Each call checks its path before it touches the disk, and raises `FilePathError`
when a rule fails:



| Rule | Rejected |
| --- | --- |
| A `str` of 1 to 1024 characters. A `list` prefix can be empty. | `""` |
| Relative, with `/` between segments. | `/a`, `a\b`, `C:a` |
| No control character (code 0 to 31) and none of `<>:"\|?*` or `\`. | `a:b`, `q?` |
| No empty, `.`, or `..` segment. | `a//b`, `../x` |
| Each segment: at most 255 UTF-8 bytes, no final `.` or space. | `a./b` |
| No Windows reserved name, with any extension or case: `CON`, `PRN`, `AUX`, `NUL`, `COM1` to `COM9`, `LPT1` to `LPT9`. | `con.txt` |
| First segment is not `_stackemic` or `_tenants` (reserved). | `_tenants/x` |
| On a write, the last segment does not differ only in case from an existing file or folder beside it. Earlier segments are not checked. | `Q1.txt` beside `q1.txt` |



A path cannot leave its location. POSIX systems do not follow symbolic links
below the location folder; Windows refuses reparse points and results outside it.

## Keep tenants apart

Inside a tenant scope, the same code works in a separate folder. A request with a
tenant has a scope; elsewhere, for example in a test, use
`stackemic.tenant_scope`:

```python
import asyncio

import stackemic

from app import api

async def main():
    with stackemic.tenant_scope("t1"):
        await api.files.write("data", "a.txt", "from t1")
        print(await api.files.list("data"))
        path = api.files.path("data", "a.txt")
        print(path.relative_to(api.files.locations()["data"]))
    print(await api.files.list("data"))

asyncio.run(main())
```

```text
('a.txt',)
_tenants/t1/a.txt
()
```

A tenant name has 1 to 256 characters, is not `.` or `..`, and contains no `/`,
`\`, or control character. To use files, it must also pass the path rules as one segment.

## Share files on a node network

With `network=Network(...)`, the files that you mark stay equal on every node
(see [Node Network](15-node-network.md)). This fragment of
`Stackemic(...)` shares `data` but keeps one folder of it local:

```python
    files=Files(network={"data": "multi_writer", "data/cache": "local"}),
    network=Network(...),
```



| `Files.network` | Rule |
| --- | --- |
| Key | `"<location>"` or `"<location>/<folder>"`, for `data`, `roaming`, or `config`. The longest matching folder wins. |
| Value | `"local"` (this node only) or `"multi_writer"`. |
| No entry | The file is local. `Network(scope="network")` makes `data` and `roaming` `"multi_writer"`. |
| No `network=` | No file is shared. |



A shared write travels like this:

```text
node A: write ──▶ blob store ──▶ replicated record ──▶ node B fetches
                                 (path, SHA-256, size)     and installs
```

- **Write.** The bytes reach the blob store before the record, so a peer can
  always fetch them. The store keeps a second copy, bounded by
  `Network(blob_store_max_bytes=...)`.
- **Install.** A peer replaces the file atomically, and skips one with the same
  size and SHA-256. A failed install is retried: the wait doubles from
  `Network(sync_interval_seconds=...)` to 30 seconds. A version can install twice.
- **Delete.** The record is marked deleted, so every node removes the file. A new
  write clears the mark. For two changes to one path, the last writer wins.
- **Adopt.** Use it after a library writes through `files.path(...)`.
- **Start.** A node records shared files that are new or changed on its disk, and
  fetches files that are missing or have another size. Start removes no record.
- **Local scope.** A node where the file is local keeps the record, logs one
  warning for the location, and does not install the file.

`write`, `delete`, and `adopt` on a shared file record it in the database. Call
them before the endpoint or job writes rows, or after a root `Session.commit()`.
Otherwise they raise `FilesTransactionError`. Local files have no such rule, and
user locations are never recorded.

## Errors

Import these classes from `stackemic.files`. An endpoint that does not catch one
answers 500.

| Error and `code` | Why | Do this |
| --- | --- | --- |
| `FilesConfigError`, `files_config_invalid` | `Files(...)` or `STACKEMIC_FILES_ROOT` has a relative path, or `Files(...)` has a bad location, key, or value. | Fix the setting; the message names it. |
| `FilePathError`, `file_path_invalid` | A path breaks a path rule. | Check user input; answer with `ValidationError`. |
| `FileLocationError`, `file_location_unknown` | Unknown location name. | Use a name from the location table. |
| `FileLocationReadOnly`, `file_location_read_only` | `write`, `delete`, or `adopt` on a site location. | Write to an application location. |
| `FilesTransactionError`, `files_transaction_open` | A shared file changes while the request holds uncommitted database writes. | Change the file first, or commit first. |
| `FileNotFoundError` (built-in) | `read`, `open`, or `adopt` on a missing file. | Answer with `NotFoundError`. |

A `DownloadFile` for a missing file answers 404 `download_file_not_found`.
