# Configure plugin activation and scope

A plugin adds behavior to an application: model fields, policies, middleware, or startup hooks.
Pass a plugin in `plugins=[...]` on `Stackemic(...)` or on one `Stack(...)`: an object with its
options, or the class when it needs none.
Use `disabled_plugins=[...]` to turn one off.

## Turn a plugin on

`SoftDelete()` marks rows as deleted and keeps them in the table. In a project with
`uv add 'stackemic[starlette]'` and `uv add --dev httpx` (test client), save this as `app.py`:

```python title="app.py"
from stackemic import GET, POST, BaseModel, Session, Stack, Stackemic
from stackemic.databases import SQLite
from stackemic.plugins.soft_delete import SoftDelete
from stackemic.schema import Integer, Mapped, String, mapped_column

class Note(Stack(BaseModel)):
    __tablename__ = "notes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    title: Mapped[str] = mapped_column(String(200), nullable=False)

    def post(self, title: str):
        note = Note(title=title)
        Session.add(note)
        Session.flush()
        return {"id": note.id, "title": note.title}

    @POST
    def archive(self, note_id: int):
        note = Session.get(Note, note_id)
        note.soft_delete()
        return {"id": note.id, "is_deleted": note.is_deleted}

    @GET
    def list(self):
        rows = SoftDelete.filter_active(Session.query(Note)).order_by(Note.id)
        return [row.title for row in rows]

api = Stackemic(
    "notes",
    stacks=[Note],
    database=SQLite(":memory:"),
    plugins=[SoftDelete()],
    mode="dev",
    policy_defaults={"auth": {"enabled": False, "required": False}},
    schema_management={"mode": "bootstrap"},
)
app = api.app
```

```python title="demo.py"
from app import Note, api
from stackemic.tooling.testing.helpers import LifespanTestClient

with LifespanTestClient(api.app) as client:
    # create two notes, archive one, list the active ones
    client.post("/notes", json={"title": "First"})
    client.post("/notes", json={"title": "Second"})
    print(client.post("/notes/archive", json={"note_id": 1}).json())
    print(client.get("/notes/list").json())
    print([column.name for column in Note.__table__.columns])  # plugin columns
```

```bash
uv run python demo.py
```

```text
{'id': 1, 'is_deleted': True}
['Second']
['id', 'title', 'created_at', 'updated_at', 'deleted_at']
```

The plugin does not filter queries: `list` calls `SoftDelete.filter_active`.
See [SoftDelete](../07-plugins/10-soft_delete.md) for the other row helpers.

`bootstrap` is for development. For a database that you keep, run
`uv run stackemic migrate init --app app:app`, then follow
[Schema Lifecycle](../09-operate/05-schema-lifecycle.md).

## Install a plugin

| Plugins | Command |
| --- | --- |
| Audit, Events, Logging, Middleware, RateLimit, SoftDelete, Timestamps | Included in `uv add stackemic` |
| Auth, caching, idempotency, telemetry | `uv add stackemic-auth stackemic-caching stackemic-idempotency stackemic-telemetry` |

## Know what is already on

An installed plugin with usable defaults turns on without `plugins=[...]`. One exception matters:
**a default does not change your models**. `SoftDelete` adds `deleted_at` only when you pass it.

Save this as `states.py`:

```python title="states.py"
from app import api

for state in api.plugin_states:
    if state.scope.name == "Note" and state.identity in ("auth", "events", "soft_delete"):
        print(f"{state.identity:12} {state.status:22} {state.source}")
```

With all the plugins above installed:

```text
auth         configuration-required installed
events       ready                  installed
soft_delete  ready                  explicit
```

| Field | Values |
| --- | --- |
| `status` | `ready`, `configuration-required` (needs your settings), `disabled` |
| `source` | `installed` (default), `explicit` (your object), `disabled` |
| `reason` | Why the plugin has this status |

## Choose the scope

```text
Stackemic(plugins=[...])          every Stack
  ├─ Stack(Note, plugins=[...])   adds or replaces, for this Stack
  └─ Stack(Tag)                   gets the application selection
```

To soft-delete notes only, remove `plugins=[SoftDelete()]` from `Stackemic(...)` and use
`stacks=[Note, Tag]`. Change the class line of `Note` to
`class Note(Stack(BaseModel, plugins=[SoftDelete()])):` and add `Tag`:

```python title="app.py (add above api)"
class Tag(Stack(BaseModel)):
    __tablename__ = "tags"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(50), nullable=False)

    def post(self, name: str):
        tag = Tag(name=name)
        Session.add(tag)
        Session.flush()
        return {"id": tag.id, "can_soft_delete": hasattr(tag, "soft_delete")}
```

```python title="scope.py"
from app import Note, Tag, api
from stackemic.tooling.testing.helpers import LifespanTestClient

with LifespanTestClient(api.app) as client:
    print(client.post("/tags", json={"name": "urgent"}).json())  # create a tag
# which tables got the column?
print("deleted_at" in Note.__table__.columns, "deleted_at" in Tag.__table__.columns)
```

```text
{'id': 1, 'can_soft_delete': False}
True False
```

Not every part of a Stack plugin stays on its Stack:

| A Stack plugin changes | Reach |
| --- | --- |
| Model fields, default policies, request checks | That Stack |
| Middleware, exception handlers, handler wrappers, change hooks, plugin tables, startup and readiness hooks | The whole application |

So `Middleware(compression=True)` on the `Note` class also compresses the responses of `Tag`.

## Change a plugin's settings

Pass a plugin with its options, `plugins=[Timestamps(now_func=my_clock)]`, or its class when it
needs none, `plugins=[Timestamps]`. Your object replaces the default in its scope. This compresses responses:

```python
from stackemic.plugins.middleware import Middleware

# in Stackemic(...):
#     plugins=[SoftDelete(), Middleware(compression=True, gzip_minimum_size=1)],
```

```python title="compress.py"
from app import api
from stackemic.tooling.testing.helpers import LifespanTestClient

with LifespanTestClient(api.app) as client:
    response = client.get("/notes/list", headers={"Accept-Encoding": "gzip"})
    print(response.headers["content-encoding"])
```

```text
gzip
```

`RateLimit(default_limit=...)` needs a `limiter=` that you own: see [Rate Limiting](../06-capabilities/07-rate-limiting.md).

## Turn a plugin off

Keep `plugins=[SoftDelete()]` on the application and `class Note(Stack(BaseModel)):`. To exclude
`Tag`, change its class line to
`class Tag(Stack(BaseModel, disabled_plugins=[SoftDelete])):`. `scope.py` prints the same two
lines.

| Rule | Result |
| --- | --- |
| Disable and pass the same plugin | Disable wins |
| `disabled_plugins=[SoftDelete]` | The class is enough to disable |
| Disable on `Stackemic(...)` | Every Stack inherits it and cannot turn the plugin on again |
| Stack without its own selection | Uses the application selection, also for route declarations such as `idempotency=True` |

## Find why a plugin does nothing

A route or Stack that needs an inactive plugin logs a warning at startup. The same findings are in
`api.plugin_diagnostics`. For example, in `Stackemic(...)` write
`disabled_plugins=[SoftDelete]` in place of `plugins=[SoftDelete()]`, and use
`class Note(Stack(BaseModel, plugins=[SoftDelete()])):`. Then run:

```python title="why.py"
from app import api

for item in api.plugin_diagnostics:
    print(item.code, item.plugin, item.status)
    print(item.reason)
```

```text
STACKEMIC_PLUGIN_INACTIVE soft_delete disabled
inherited app disable wins over explicit customization
```

A diagnostic also has `scope`, `locations`, `behavior`, and `remedy`.



| You see | Why | Do this |
| --- | --- | --- |
| `plugins[0] must be an initialized Plugin object implementing build(ctx).` | The entry is not a plugin | Pass a plugin object or class |
| `Duplicate explicit plugin name 'soft_delete' in scope 'app'.` | Two objects of one plugin | Keep one |
| `RateLimit(default_limit=...) requires a limiter callable; ...` | A default limit has no backend | Pass `limiter=` |
| `STACKEMIC_PLUGIN_CONFIGURATION_REQUIRED` | The plugin needs settings | Pass a configured object |
| `STACKEMIC_PLUGIN_INACTIVE` | The plugin is disabled, or a shared model kept another selection | Read `reason` and `remedy` |
| `503 idempotency_backend_unavailable` | An `idempotency=True` route has idempotency disabled | Remove the disable |



A cached route without an active cache runs uncached.

Two applications that reuse one model class share its columns. The first selection stays, and the
second application logs `STACKEMIC_PLUGIN_INACTIVE`. Use separate classes for separate schemas.

## Next steps

- [Plugins](../06-capabilities/00-plugins.md) explains what a plugin is.
- [Publish endpoints through adapters](02-publish-endpoints.md) publishes endpoints through adapters.
- [Plugin contracts](../10-reference/16-plugin-contracts.md) shows how your own plugin calls private model
  methods. Read a returned stream inside `with` or `async with`: an early exit rolls it back.
