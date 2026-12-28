# Audit

## Purpose and ownership

Record who changed which record, and what changed. Your endpoint writes each entry with
`self.audit`. Nothing watches SQL writes for you.

```text
endpoint ─▶ self.audit.log_*() ─▶ AuditEntry ─▶ your handler
                                                or a list in memory
```

## Install

```bash
uv add 'stackemic[starlette]'  # includes stackemic-audit
uv add --dev httpx             # for the in-process test client on this page
```

## Configure

Save this application as `app.py`. Each route changes a note, then records the change:

```python title="app.py"
from stackemic import DELETE, PATCH, POST, BaseModel, Session, Stack, Stackemic
from stackemic.databases import SQLite
from stackemic.plugins.audit import Audit

class Note(Stack(BaseModel)):
    __tablename__ = "notes"
    text: str

    @POST("")
    def create(self, text):
        note = Note(text=text)
        Session.add(note)
        Session.flush()  # assigns note.id
        self.audit.log_create(note.id, source="api")
        return {"id": note.id}

    @PATCH("{note_id}")
    def rename(self, note_id: str, text: str):
        note = Session.get(Note, note_id)
        old, note.text = note.text, text
        self.audit.log_update(note_id, changes={"text": [old, text]})
        return {"id": note_id}

    @DELETE("{note_id}")
    def remove(self, note_id: str):
        Session.delete(Session.get(Note, note_id))
        self.audit.log_delete(note_id)
        return {"id": note_id}

api = Stackemic(
    "audited-notes",
    stacks=[Note],
    database=SQLite(":memory:"),
    plugins=[Audit()],
    mode="dev",  # builds the table at startup
    policy_defaults={"auth": {"enabled": False, "required": False}},  # demo only: public routes
)
app = api.app
```

`Audit()` has no options, and you can leave it out: `self.audit` and `api.audit` exist on every
application. The route option `audit=True` records nothing.

The demonstration turns authentication off. Keep your Auth configuration to record real users.

## Verify

Save `verify.py` beside `app.py`:

```python title="verify.py"
from app import api
from stackemic.tooling.testing.helpers import LifespanTestClient

with LifespanTestClient(api.app) as client:
    note_id = client.post("/notes", json={"text": "Draft"}).json()["id"]
    client.patch(f"/notes/{note_id}", json={"text": "Approved"})
    client.delete(f"/notes/{note_id}")

entries = api.audit.get_entries(table_name="notes")
for entry in entries:
    print(entry.action.value, entry.changes, entry.extra.get("source"))
assert [entry.action.value for entry in entries] == ["create", "update", "delete"]
assert {entry.record_id for entry in entries} == {note_id}
row = entries[0].to_dict()
print(sorted(row))
print(row["extra"])
print("3 audit entries verified")
```

```bash
uv run python verify.py
```

The output without the log lines:

```text
create {} api
update {'text': ['Draft', 'Approved']} None
delete {} None
['action', 'changes', 'extra', 'record_id', 'table_name', 'timestamp', 'user_id']
{'source': 'api', 'application_id': 'root', 'project_key': 'audited-notes'}
3 audit entries verified
```

## Send entries to your own store

By default, entries stay in a list in memory. Give a `handler` to store them elsewhere, and a
`user_resolver` to fill `user_id`. This script also records entries outside an endpoint:

```python title="record.py"
from app import api
from stackemic.runtime.serve.context_services import AuditAction, AuditEntry

def store(entry):
    print(entry.action.value, entry.table_name, entry.record_id, entry.user_id)

api.audit.configure(handler=store, user_resolver=lambda: "u-42")
api.audit.log_delete("notes", "n1")
api.audit.log(AuditEntry(AuditAction.UPDATE, "notes", "n1", changes={"text": "B"}))
api.audit.configure()  # back to the defaults
api.audit.log_create("notes", "n2")
api.audit.log_create("notes", "n3")
print([e.record_id for e in api.audit.get_entries(action="create", limit=1)])
api.audit.clear_entries()
print(api.audit.get_entries())
```

```text
delete notes n1 u-42
update notes n1 u-42
['n3']
[]
```



| `api.audit.configure(...)` | Default | Effect |
| --- | --- | --- |
| `handler` | `None` | `handler(entry)` receives each entry. The list in memory gets nothing |
| `user_resolver` | `None` | Returns the `user_id` of an entry that has none. If it raises, `user_id` stays `None` |
| `enabled` | `True` | `False` discards all entries |



Each `configure()` call replaces all three settings: `configure(handler=h)` resets `user_resolver`
to `None`. The settings and the list are shared by all applications of the process. To tell
applications apart, read `entry.extra["application_id"]`.

## Record and read entries



| Call | Effect |
| --- | --- |
| `self.audit.log_create(record_id, **extra)` | Records a creation |
| `self.audit.log_update(record_id, changes=None, **extra)` | Records an update. `changes` defaults to `{}` |
| `self.audit.log_delete(record_id, **extra)` | Records a deletion |
| `log_create(table, record_id)` | Names the table. All three methods also accept `table_name="..."` |
| `api.audit.log(entry)` | Records an `AuditEntry` that you build |
| `api.audit.get_entries(table_name=None, action=None, limit=None)` | Reads the list in memory. `action` is `"create"`, `"update"` or `"delete"`. A positive `limit` keeps the newest entries |
| `api.audit.clear_entries()` | Empties the list in memory |



Inside an endpoint, the table is that of the route's model. Import `AuditEntry` and `AuditAction`
from `stackemic.runtime.serve.context_services`.



| `AuditEntry` field | Content |
| --- | --- |
| `action` | `AuditAction.CREATE`, `UPDATE` or `DELETE` (a `str` enum) |
| `table_name` | The table |
| `record_id` | The record identifier |
| `user_id` | From `user_resolver`, or `None` |
| `timestamp` | UTC time without a time zone |
| `changes` | A mapping |
| `extra` | Your keyword arguments. In an endpoint, Stackemic adds `application_id`, and `project_key` and `activation_identities` when present |



`entry.to_dict()` returns the same keys, with `action`, `record_id` and `timestamp` as strings.

## Limits and failure behavior



| You see | Why | Do this |
| --- | --- | --- |
| `RuntimeError`: `Cannot infer table name outside an endpoint context.` | No endpoint gives the table | Pass the table: `log_create("notes", id)` |
| The request answers `500` | The `handler` raised | Catch errors in the handler |
| An entry exists for a change that was rolled back | The entry is recorded at the call, not at commit | Store entries in a way that follows your transaction |
| Old entries are missing | The list keeps the newest 10 000 entries, and a restart empties it | Use a `handler` with durable storage |
| `record_id` is `None` in `to_dict()` | The identifier is `0` or empty | Read `entry.record_id` |



The list in memory is not a compliance log. Stackemic does not redact `changes` or `extra`: keep
passwords and tokens out of them.

Next: [Auth](02-auth.md) to know who the user is, and
[Configure plugin activation and scope](../03-guides/01-plugin-activation.md) for plugin scope.
