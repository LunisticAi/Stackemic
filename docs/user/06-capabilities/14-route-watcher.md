# Route Watcher

The route watcher reads files and folders while your application runs. An endpoint reads the latest content, and a private method runs when the content changes. Use it for live settings, reference data, or imports, not for data that belongs in the database.

## Watch a file and a folder

Three declarations cover the common cases. The route watcher is a built-in plugin in the default plugin set, so you register nothing.

```python title="app.py"
from pathlib import Path

from stackemic import GET, BaseModel, Folder, SchemaManagementConfig, Stack, Stackemic, watch
from stackemic.databases import SQLite

class Settings(Stack(BaseModel)):
    __tablename__ = "settings"

    @GET(watcher="config/features.json")
    def current(self):
        return {"features": self.watcher.current, "version": self.watcher.version}

    @watch("config/features.json")
    def report_features(self):
        print("features changed:", self.watcher.current)

    @watch(Folder("projects", include="**/*.json"))
    def import_projects(self):
        for change in self.ctx.watcher_event.changes:
            print("project", change.kind, change.path)

api = Stackemic(
    "watcher-demo",
    project_root=Path(__file__).parent,
    stacks=[Settings],
    database=SQLite(str(Path(__file__).parent / "watcher.db")),
    mode="dev",
    schema_management=SchemaManagementConfig(mode="bootstrap"),
    policy_defaults={"auth": {"enabled": False, "required": False}},
)
app = api.app
```

This script starts the application, calls the endpoint, changes the files, and calls it again:

```python title="demo.py"
import time
from pathlib import Path

from stackemic.tooling.testing.helpers import LifespanTestClient

from app import app

features = Path("config/features.json")
features.parent.mkdir(exist_ok=True)
features.write_text('{"beta": false}')
Path("projects").mkdir(exist_ok=True)

with LifespanTestClient(app) as client:
    time.sleep(1)
    print(client.get("/settings/current").json())

    features.write_text('{"beta": true}')
    Path("projects/atlas.json").write_text('{"name": "Atlas"}')
    time.sleep(6)  # a file is read every 5 s, a folder is scanned every 1 s

    print(client.get("/settings/current").json())
```

`uv run python demo.py` prints this after the startup report line:

```text
{'features': {'beta': False}, 'version': 1}
project added atlas.json
features changed: {'beta': True}
{'features': {'beta': True}, 'version': 2}
```

To call a running server instead, start `uv run stackemic run app:app` and run `curl http://127.0.0.1:8000/settings/current`.



| You declare | The application | A change calls |
| --- | --- | --- |
| `watcher=` or `watchers=` on an HTTP decorator | Keeps a read handle, which reads a file every 5 seconds | Nothing. The endpoint sees the latest read value. |
| `@watch("path")` | Reads the file every 5 seconds. No option of `@watch` changes this. | The private method |
| `@watch(Folder(...))` | Scans the folder, every second by default | The private method, once for each settled set of changes |



A relative path starts at the project root. A watcher changes what your code reads and runs `@watch` methods. It never adds or changes routes, tools, clients, schemas, or tables.

## Read files in an endpoint

`watcher="path"` gives `self.watcher`. `watchers={...}` gives one `self.watchers.<name>` for each file. Use one of the two on a decorator.

Add to `Settings`, with `["free"]` in `config/plans.json`:

```python
    @GET(watchers={"features": "config/features.json", "plans": "config/plans.json"})
    def summary(self):
        return {
            "features": self.watchers.features.current,
            "plans": self.watchers.plans.current,
        }
```

`GET /settings/summary` returns:

```text
{'features': {'beta': True}, 'plans': ['free']}
```

A file handle has these members:



| Member | Value |
| --- | --- |
| `current` | Parsed JSON for a `.json` file, text for any other file |
| `raw` | The text of the file |
| `version` | A number that grows when the file state changes. It counts in memory, so each process starts again. |
| `exists` | Whether the file exists |
| `path` | The resolved path |
| `running` | Whether the handle polls the file |
| `last_error` | The read or parse error, else the error of the last failed delivery |
| `delivery` | A `DeliveryStatus`, see [Delivery and retries](#delivery-and-retries) |
| `snapshot()` | The frozen state: `path`, `exists`, `current`, `raw`, `version`, `last_error`, `mtime`, `mtime_ns`, `size`, `updated_at` |
| `refresh()` | Reads the file now. It never calls `@watch`. |
| `poll()` | Reads the file now and delivers a pending change |
| `acknowledge()` | Skips the pending change |



Reading `current` does not read the disk. A file that is missing, not valid JSON, not UTF-8, or not readable keeps the last good `current` and sets `last_error`.

## Run a method when a file changes

A `@watch` method is private: no route, CLI command, MCP tool, or client exposes it. It takes only `self`. It may be `async`.

```python
    @watch("config/features.json")                     # one file: self.watcher
    def reload_features(self): ...

    @watch(features="config/features.json",            # several files:
           plans="config/plans.json")                  # self.watchers.<name>
    def reload_prices(self): ...
```

`self.ctx` tells the method why it runs:



| Value | Content |
| --- | --- |
| `self.ctx.watcher_event` | For a file: `name`, `path`, `snapshot`, `previous`, `id`, `attempt`. For a folder: see [Watch a folder](#watch-a-folder). |
| `self.ctx.watcher_owner` | The class name |
| `self.ctx.watcher_method` | The method name |
| `self.ctx.watchers` | The declared targets, by name |
| `self.ctx.watcher_tenant` | Set for a `Folder` that names a tenant |



`previous` is the snapshot of the last successful delivery, and `snapshot` is the new one. A deleted file also calls the method. A file with a read or parse error does not call it.

A `@watch` method has no commit option. The runtime commits when the method returns, and `Session.commit()` follows the root and nested rule of [Endpoint Decorators and Autostart](../10-reference/03-endpoint-decorators-and-autostart.md).

## Watch a folder

A `Folder` watches many files as one set. In the first example, the new file `atlas.json` arrives as one `added` change.

`Folder` works in `@watch`, `watcher=`, `watchers=`, and `self.watchers.sync(...)`.



| Field | Default | Meaning |
| --- | --- | --- |
| `path` | `""` | The folder below the location, relative and without `..`. `""` is the location root. |
| `location` | `"project"` | The files location, see [Files](16-files.md) |
| `include` | `("**",)` | Globs of the files to report, relative to the folder. A string means one glob. |
| `exclude` | `()` | Globs of the files to skip |
| `recursive` | `True` | `False` watches the direct files only, see [Watch the direct files only](#watch-the-direct-files-only) |
| `poll_interval` | `1.0` | Seconds between two scans, greater than 0 |
| `settle_seconds` | `0.5` | A change set is delivered after this time without a new change. 0 or more. |
| `max_settle_seconds` | `10.0` | The longest wait after the first change. Not less than `settle_seconds`. |
| `max_entries` | `10000` | The most files that the folder can hold, subfolders included, 1 or more. With `recursive=False`, only direct files count. More files set `last_error`. |
| `missing` | `"hold"` | `"hold"` keeps the last state and sets `last_error` while the folder is missing. `"empty"` reads it as a folder with no files. |
| `tenant` | `"current"` | `"current"`, a tenant id, or `None` for the shared folder |
| `scope` | `"local"` | `"network"` delivers on one node only, see [Network scope](#network-scope) |
| `overlap` | `"warn"` | `"error"` raises on an [overlap](#share-scanning-between-folder-watchers) |



A folder that is missing at the start counts as empty, so its first files are reported, also with `"hold"`.

| Glob | Matches |
| --- | --- |
| `**` as a whole segment | Zero or more folders |
| `*` | Any characters inside one segment |
| `?` | One character |
| `[...]`, `[!...]` | One character inside, or outside, the class |

A file is reported when it matches one `include` glob and no `exclude` glob. An absolute glob, an empty, `.` or `..` segment, or an unclosed `[` raises `ValueError`.

The `FolderWatcherEvent` has these fields:



| Field | Content |
| --- | --- |
| `changes` | `FileChange` items: `path`, `kind` (`"added"`, `"modified"`, `"deleted"`), `sha256`, `size` |
| `files` | Each path with its `FileState`: `sha256`, `size`, `mtime_ns` |
| `name`, `path` | The watcher name and the folder path |
| `id`, `attempt` | The change set and the try number, from 1 |



A deleted file has no `sha256` and no `size`. A rename is one `deleted` and one `added` change. A new modification time alone is no change.

The scan never follows links and never reports them. It also skips dotfiles, the staging files of the files API (`.<name>.stage-<hex>`), and `_stackemic` and `_tenants` at a location root. It hashes binary files without loading them into memory.

A folder handle has `files`, `last_error`, `version`, `delivery`, `running`, `path`, and `acknowledge()`. `files` is the state that the last successful delivery saw.

### Watch the direct files only

Use `recursive=False` when only the files at the top of a folder matter, and its subfolders can be
large. The scan lists one folder and opens no subfolder.

```text
  boards/
  ├─ board.json          reported
  ├─ notes.md            reported
  ├─ src/                not opened
  └─ node_modules/       not opened
```

```python
from stackemic import BaseModel, Folder, Stack, watch

class Boards(Stack(BaseModel)):
    __tablename__ = "boards"

    @watch(Folder("boards", recursive=False))
    def show_changes(self):
        for change in self.ctx.watcher_event.changes:
            print(change.kind, change.path)
```

While the application runs, create, change, and delete `boards/board.json`, and wait more than two
seconds after each step. The method prints:

```text
added board.json
modified board.json
deleted board.json
```

A change in `boards/src/` prints nothing, and a new subfolder is not an event. The `include` and
`exclude` globs do not have this effect: they select the files to report after the scan has read
every subfolder.

## Manage watchers at runtime

`self.watchers.sync(...)` sets the watchers of one namespace. It adds the new names, starts them, and removes the names that you leave out. The callback in `call=` is an undecorated method of a model or Stack.

Add to `Settings`, with `POST` in the import and `[]` in `feeds/rss.json`:

```python
    @POST
    def follow(self):
        handles = self.watchers.sync(
            "feeds",
            {"rss": "feeds/rss.json"},
            call=Settings.record_feed,
            payload=lambda name, event: {"source": name, "items": len(event.snapshot.current)},
        )
        return sorted(handles)

    def record_feed(self, source: str, items: int):
        print("feed", source, "has", items, "items")
```

`POST /settings/follow` returns `['rss']`. After `feeds/rss.json` changes to `["a", "b"]`, the application prints:

```text
feed rss has 2 items
```



| Argument | Default | Meaning |
| --- | --- | --- |
| `namespace` | required | A non-empty group name |
| `targets` | required | Name to path or `Folder`. `{}` removes all watchers of the namespace. |
| `call` | required | The method that a change runs |
| `payload` | `None` | The arguments of `call`: a mapping, or a callable that returns a mapping or `None`. The callable gets those of `event`, `namespace`, `name`, `path` that it names. |
| `poll_interval` | `5.0` | Seconds between two reads of a file target. A `Folder` uses its own. |
| `base_path` | project root | The start of relative file targets |



`sync` returns a dict of name to handle. `self.watchers.<name>` holds only the watchers of the decorator, so use the returned handles. The callback gets `self.ctx.watcher_event`, `watcher_namespace`, `watcher_key`, `watcher_registry_name`, and `watcher_path`.

## Delivery and retries

A change reaches the method at least once. This method fails twice:

```python
    @watch(Folder("inbox"))
    def load_inbox(self):
        event = self.ctx.watcher_event
        print("try", event.attempt, [change.path for change in event.changes])
        if event.attempt < 3:
            raise RuntimeError("not ready")
```

A new `inbox/order.csv` prints:

```text
try 1 ['order.csv']
try 2 ['order.csv']
try 3 ['order.csv']
```



| The method | The runtime |
| --- | --- |
| Returns | Records the change as handled. Clears the delivery error. |
| Raises an exception | Logs it, keeps the change, and sets `last_error` and `delivery`. It retries after 1 s, 2 s, 4 s, up to 60 s, without a limit. |
| Raises `DeliveryDeferred` | Keeps the change and tries again on the next read. This is not an error. |
| Is still running | Starts no other try for this watcher |



New changes join a pending set, and a folder set settles again. A set that reverts to the handled content disappears, with its error.

`delivery` is a `DeliveryStatus`: `pending_changes`, `failures`, `error`, `last_failure_at`, `next_attempt_at`. A failed delivery does not change readiness.

Each `@watch` method and each decorator has its own handle. So the handle of an endpoint never shows the errors of a `@watch` method. Read them on `self.watchers` inside that method, or on the handles from `sync`. `acknowledge()` on such a handle skips a change that can never succeed.

`event.id` stays the same for all tries of one change set, and each process makes new ids. Make the method safe to run twice, and build idempotency keys from `event.id`, not from `version`:

```python
self.jobs.enqueue(..., idempotency_key=f"import:{event.id}")  # inside the method
```

All disk access of a folder watcher goes through `stackemic.files.disk` (`scan` and `digest`). Do
not add a second path that reads a folder below a location. The file watcher keeps its own thread
and its content snapshot.

## Control when watching starts

```text
  app start ──▶ first read (no @watch call) ──▶ poll ──▶ change ──▶ @watch
```

- Watchers start with the application lifespan and stop with it.
- The first read only records the state. A change made while no application runs is not an event. To reconcile at start, read `handle.files`.
- A CLI worker process of an installed application runs no watcher. The running application owns them.

To keep watchers idle until an endpoint needs them, add `autostart` to an endpoint that has `watcher=` or `watchers=`:

```python
    @GET(watcher="config/features.json", autostart="watchers")  # or "route_watcher"
    def current(self):
        return self.watcher.current
```

All watchers of the application, `@watch` methods included, then start on the first admitted call to that endpoint. Auth, rate limits, validation, and the cache lookup run before the start. See [Endpoint Decorators and Autostart](../10-reference/03-endpoint-decorators-and-autostart.md).

## Network scope

`Folder(scope="network")` delivers each change set on one node of a network. It needs `network=Network(...)` on `Stackemic`.

```text
  change ──▶ node A holds lease watch.<hash> ──▶ calls the method
         └─▶ node B has no lease ──▶ keeps the change pending, no error
```

A node that takes the lease later delivers every change since its own start, in one set. This includes changes that the earlier node delivered, so the method must accept them again. For leases, see [Network tasks and leases](17-network-tasks-and-leases.md).

## Share scanning between folder watchers

One scanner serves all watchers of a tree in the process. It hashes a changed file once, whatever the number of its watchers.

```text
  watcher A: Folder("projects")   ─┐
  watcher B: Folder("projects")   ─┼─▶ one scanner for projects/
  watcher C: Folder("projects/x") ─┘            │
                                                ▼
                                 one delivery thread per application
```

A scanner of a parent folder also serves the folders below it, and a handover loses no change. A watcher with `recursive=False` shares a scanner only with `recursive=False` watchers of the same folder. A large tree below the folder never puts it over its `max_entries`. The delivery thread runs one folder method at a time, so a slow method delays the others.

An overlap that is probably a mistake gives a warning:

| Overlap | Cause |
| --- | --- |
| `duplicate` | Two names declare the same folder for the same work. They share one handle. |
| `double_delivery` | One method watches a folder and a folder or file inside it, so it runs twice. A `recursive=False` folder does not hold its subfolders, so `Folder("p", recursive=False)` and `Folder("p/x")` do not overlap. |

For `sync`, the same work means the same application, `call`, and `payload`. At start the warning is a `UserWarning`. At runtime it is one log line for each overlap. The editor also warns about nested folders in one `@watch`.

## Merged applications, Orbits, and tenants

- Each application and model has its own watchers, also with the same class name in a merged child, an Orbit, or a Factory.
- A `Folder` always belongs to the files of the root application.
- With `tenant="current"`, `sync` watches `_tenants/<tenant>` of the caller, and the callback runs with that tenant.
- A `@watch` with `tenant="current"` watches the shared folder.

## Fix watcher errors



| You see | Why | Do this |
| --- | --- | --- |
| `Cannot supply both watcher and watchers` | One decorator has both | Keep one |
| `@watch needs a path: @watch('config/feed.json').` | `@watch` has no target | Give a path or a `Folder` |
| `@watch takes one path or named paths, not both.` | Both forms are mixed | Name every path |
| `@watch needs a method without parameters besides self.` | The method has a parameter | Read `self.ctx.watcher_event` |
| `... is a reserved route name` | A `@watch` method is named `get`, `post`, `put`, `patch`, or `delete` | Rename it |
| `@watch methods cannot also be an HTTP endpoint` (or job, network task) | Two roles on one method | Split the method |
| `Watcher '...' path is a folder; use Folder(...)` | A plain path names a folder | Use `Folder(...)` |
| `file path must be relative` | A `Folder` has an absolute path | Use `location` and a relative path |
| `Folder(scope='network') needs network=Network(...) on Stackemic.` | No network | Add `network=` |
| `WatcherOverlapError` | Overlap with `overlap="error"` | Remove one watcher |
| `last_error`: `Path does not exist: ...` | The file is missing | Create it |
| `last_error`: `Folder does not exist: ...` | The folder is missing, `missing="hold"` | Create it, or use `"empty"` |
| `last_error`: `Folder has more than N entries: ...` | Too many files in the folder | Use `recursive=False`, watch a smaller folder, or raise `max_entries` |
| `endpoint_autostart_unavailable` | `autostart="watchers"` without `watcher=` | Add the metadata |



## Next steps

- [Factories and Artefacts](../05-composition/05-factories.md) builds dynamic resources.
- [Configure plugin activation and scope](../03-guides/01-plugin-activation.md) explains the plugin lifecycle.
