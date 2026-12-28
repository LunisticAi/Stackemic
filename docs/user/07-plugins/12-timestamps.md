# Timestamps

## Purpose and ownership

Every Stackemic model records when a row was created (`created_at`) and last changed
(`updated_at`). `BaseModel` does this itself, so you do not need a plugin for it.
`Timestamps` adds these two fields only to a model that lacks them, and every `BaseModel`
subclass already has them.

`BaseModel` fills the two fields at these moments:

```text
create a row ──▶ BaseModel sets created_at and updated_at
change the row ──▶ BaseModel sets updated_at only
```

## Install

```bash
uv add 'stackemic[starlette]'  # includes stackemic-timestamps
uv add --dev httpx  # for the in-process test client on this page
```

## Configure

This complete application returns both fields. No endpoint sets them:

```python title="app.py"
from stackemic import GET, PATCH, POST, BaseModel, SchemaManagementConfig, Session, Stack, Stackemic
from stackemic.databases import SQLite
from stackemic.plugins.timestamps import Timestamps

def times(note):
    return {"id": note.id, "created_at": note.created_at, "updated_at": note.updated_at}

class Note(Stack(BaseModel)):
    __tablename__ = "notes"
    text: str

    @POST("")
    def create(self, text):
        note = Note(text=text)
        Session.add(note)
        Session.flush()
        return times(note)

    @PATCH("{id}")
    def change(self, id, text):
        note = Session.get(Note, id)
        note.text = text  # no line for updated_at
        Session.flush()
        return times(note)

    @GET("{id}")
    def read(self, id):
        return times(Session.get(Note, id))

api = Stackemic(
    "timestamped-notes",
    stacks=[Note],
    database=SQLite("timestamps-demo.db"),
    prefix="/api",
    plugins=[Timestamps()],  # changes nothing on this model
    mode="dev",
    schema_management=SchemaManagementConfig(mode="bootstrap"),
    policy_defaults={"auth": {"enabled": False, "required": False}},  # demo only: public routes
)
app = api.app
```

### Options



| Name | Default | Effect |
| --- | --- | --- |
| `Timestamps(now_func=...)` | `utc_now` | A function with no arguments that returns a `datetime`. It fills only fields that the plugin adds, so it has no effect on a `BaseModel` model. |



The package also exports `utc_now()`, the current UTC time without a time zone.
`Timestamps.get_timestamp_columns()` returns
`{"created_at": "datetime", "updated_at": "datetime"}`. Register an instance: a model
cannot inherit from `Timestamps`.

### Use your own clock

Declare the column on the model. In `app.py`, add the imports and the clock, then the field
to `Note`:

```python
from datetime import datetime

from stackemic.schema import DateTime, Mapped, mapped_column

def clock() -> datetime:
    return datetime(2030, 1, 1)

# inside class Note
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=clock, onupdate=clock, nullable=False
    )
```

The `updated_at` of a `POST` answer is then:

```text
2030-01-01T00:00:00
```

## Verify

Create the first revision from the models. Commit the files in `migrations/versions/`.

```bash
uv run stackemic migrate init --app app:api
uv run alembic upgrade heads
uv run alembic revision --autogenerate -m "initial schema"
uv run alembic upgrade heads
```

Save `verify.py` beside `app.py`:

```python title="verify.py"
from app import api
from stackemic.tooling.testing.helpers import LifespanTestClient

with LifespanTestClient(api.app) as client:
    created = client.post("/api/notes", json={"text": "Draft"}).json()
    print("POST ", created["updated_at"])
    changed = client.patch(f"/api/notes/{created['id']}", json={"text": "Published"}).json()
    print("PATCH", changed["updated_at"])
    assert changed["created_at"] == created["created_at"]
    assert changed["updated_at"] > created["updated_at"]
    assert client.get(f"/api/notes/{created['id']}").json() == changed
print("timestamps verified")
```

```bash
uv run python verify.py
```

```text
POST  2026-12-23T15:28:28.600965
PATCH 2026-12-23T15:28:28.613502
timestamps verified
```

## Limits and failure behavior



| You see | Why | Do this |
| --- | --- | --- |
| `updated_at` does not change after a save | No value changed, so no `UPDATE` ran. | Nothing: the row did not change. |
| `updated_at` does not change after raw SQL or an external tool | The model sets the value, not the database. | Set the column in that statement. |
| `now_func` has no effect | The model already has both fields. | Declare the column on the model. |
| A time without a zone, such as `2026-12-23T15:23:01` | Times are stored as UTC without a zone. | Read it as UTC, not as local time. |



ORM changes and `update(Note)` statements both set `updated_at`. The two fields are not a
change history, and clocks on several hosts can differ. For a record of each change, see
[Audit](01-audit.md).
