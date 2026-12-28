# SoftDelete

## Purpose and ownership

`SoftDelete` lets users restore a deleted record. Your code marks the row with a `deleted_at` time instead of
removing it. Use it when a delete must be reversible.

```text
                        row.soft_delete()
┌───────────────────┐ ─────────────────▶ ┌──────────────────────┐
│ deleted_at = NULL │                    │ deleted_at = a time  │
│ active            │ ◀───────────────── │ deleted, still stored│
└───────────────────┘   row.restore()    └──────────────────────┘
```

## Install

```bash
uv add 'stackemic[starlette]'  # includes stackemic-soft-delete
uv add --dev httpx  # for the in-process test client on this page
```

## Configure

Put `SoftDelete()` in `plugins=`. It takes no arguments, and it adds a `deleted_at` column and three row
helpers to the models that it covers. You write the endpoints that use them.

```python title="app.py"
from stackemic import DELETE, GET, POST, BaseModel, SchemaManagementConfig, Session, Stack, Stackemic
from stackemic.databases import SQLite
from stackemic.errors import NotFoundError
from stackemic.plugins.soft_delete import SoftDelete

def find(id):
    note = Session.get(Note, id)
    if note is None:
        raise NotFoundError("Note not found")
    return note

class Note(Stack(BaseModel)):
    __tablename__ = "notes"
    text: str

    @POST("")
    def create(self, text: str):
        note = Note(text=text)
        Session.add(note)
        Session.flush()
        return {"id": note.id}

    @DELETE("{id}")
    def delete(self, id: str):
        note = find(id)
        note.soft_delete()  # sets deleted_at; the row stays
        return {"deleted": note.is_deleted}

    @POST("{id}/restore")
    def restore_note(self, id: str):
        note = find(id)
        note.restore()  # sets deleted_at back to None
        return {"deleted": note.is_deleted}

    @GET("counts")
    def counts(self):
        return {
            "active": SoftDelete.filter_active(Session.query(Note)).count(),
            "deleted": SoftDelete.only_deleted(Session.query(Note)).count(),
            "all": Session.query(Note).count(),
        }

api = Stackemic(
    "restorable-notes",
    stacks=[Note],
    database=SQLite(":memory:"),
    prefix="/api",
    plugins=[SoftDelete()],  # adds the deleted_at column
    mode="dev",
    schema_management=SchemaManagementConfig(mode="bootstrap"),
    policy_defaults={"auth": {"enabled": False, "required": False}},  # demo only: public routes
)
app = api.app
```

The application is public and uses a disposable in-memory database, to keep the example short. Protect the
delete and restore routes of a real application.

## Verify

Create a note, delete it, and restore it:

```python title="verify.py"
from app import api
from stackemic.tooling.testing.helpers import LifespanTestClient

with LifespanTestClient(api.app) as client:

    def call(method, path, **options):
        reply = client.request(method, f"/api/notes{path}", **options)
        print(f"{method:6} {path or '/':10}", reply.status_code, reply.json())
        return reply.json()

    note = call("POST", "", json={"text": "Keep for recovery"})
    call("GET", "/counts")
    call("DELETE", f"/{note['id']}")
    assert call("GET", "/counts") == {"active": 0, "deleted": 1, "all": 1}
    call("POST", f"/{note['id']}/restore")
    assert call("GET", "/counts") == {"active": 1, "deleted": 0, "all": 1}
print("soft delete and restore verified")
```

```bash
uv run python verify.py
```

The output, without the log lines (your ids differ):

```text
POST   /          201 {'id': '03179162-9cfb-4ba7-bcb3-ed9e5f05ef39'}
GET    /counts    200 {'active': 1, 'deleted': 0, 'all': 1}
DELETE /03179162-9cfb-4ba7-bcb3-ed9e5f05ef39 200 {'deleted': True}
GET    /counts    200 {'active': 0, 'deleted': 1, 'all': 1}
POST   /03179162-9cfb-4ba7-bcb3-ed9e5f05ef39/restore 201 {'deleted': False}
GET    /counts    200 {'active': 1, 'deleted': 0, 'all': 1}
soft delete and restore verified
```

The total stays `1`, because every row stays in the table.

## Hide deleted rows

The plugin does not filter your queries. A query and `Session.get` still return deleted rows, so filter them
yourself. Add to `Note`:

```python
    @GET("")
    def list_notes(self):
        query = SoftDelete.filter_active(Session.query(Note))
        return {"notes": [note.text for note in query]}

    @GET("{id}")
    def read(self, id: str):
        note = find(id)
        if note.is_deleted:
            raise NotFoundError("Note not found")
        return {"text": note.text}
```

Create the notes `old` and `new`, delete `old`, then call `GET /api/notes`, `GET /api/notes/{id of old}`, and
`GET /api/notes/counts`:

```text
{'notes': ['new']}
404 Note not found
{'active': 1, 'deleted': 1, 'all': 2}
```

## Helpers and filters



| Name | Effect |
| --- | --- |
| `row.soft_delete()` | Sets `deleted_at` to the current UTC time, without a time zone. A second call replaces it. |
| `row.restore()` | Sets `deleted_at` to `None` |
| `row.is_deleted` | A property: `True` when `deleted_at` has a value |
| `SoftDelete.filter_active(query)` | Adds `deleted_at IS NULL` |
| `SoftDelete.only_deleted(query)` | Adds `deleted_at IS NOT NULL` |
| `SoftDelete.include_deleted(query)` | Returns the query as it is. It does not remove a filter. |
| `SoftDelete.get_soft_delete_column()` | Returns `"deleted_at"` |



The row helpers change the row and do not commit: the endpoint transaction saves the change. The filters accept
`Session.query(...)` and `select(...)`.

## Limits and failure behavior



| You see | Why | Do this |
| --- | --- | --- |
| Deleted rows in a result | No filter on that query or lookup | Filter it, or check `is_deleted` |
| Deleted rows in a join | A filter covers only the first entity of the query | Add `deleted_at.is_(None)` for each other model |
| A filter does nothing | The first entity has no `deleted_at`, so the query is unchanged | Check the plugin scope |
| `restore() missing 1 required positional argument` | An endpoint named `restore` replaces the row helper. So does one named `soft_delete` or `is_deleted`: `if row.is_deleted:` is then always true. | Rename the endpoint, as `restore_note` does |
| A unique value cannot be used again | The deleted row still holds it | Decide on a reuse rule |
| `TypeError: Plugin name declarations through model bases are not supported.` | A class inherits from `SoftDelete` | Register `SoftDelete()` in `plugins=` |



A `deleted_at` annotation on your model is kept, so check that it fits. There is no deletion history, purge,
or cascade. A soft delete does not erase private data.

For an existing database, add a migration for `deleted_at`: see
[Schema Lifecycle](../09-operate/05-schema-lifecycle.md).

## Next steps

- [Configure plugin activation and scope](../03-guides/01-plugin-activation.md): choose the models that a plugin covers.
- [Timestamps](12-timestamps.md): record when each row is created and changed.
