# Stack Inheritance

Inheritance makes variants of one resource: write the shared fields and endpoints once, then add or replace
what differs. For two resources that work together, use a hybrid stack
([Hybrid Stacks](03-hybrid-stacks.md)).

## Make two variants of a model

`Party` holds what both variants share. It has no `__tablename__`, so each child gets its own complete
table.

```python title="app.py"
from stackemic import BaseModel, GET, POST, Session, Stack, Stackemic
from stackemic.databases import SQLite
from stackemic.schema import Mapped, String, mapped_column

class Party(BaseModel):  # shared base: no __tablename__, so no table
    name: Mapped[str] = mapped_column(String(120), nullable=False)

    @classmethod
    def insert(cls, name):
        row = cls(name=name)
        Session.add(row)
        Session.flush()
        return row.name

    @GET("kind")
    def kind(self):
        return "standard"

class Account(Party):
    __tablename__ = "accounts"  # inherits kind

    @POST
    def open(self, name: str):
        return Account.insert(name)

class ManagedAccount(Party):
    __tablename__ = "managed_accounts"

    @POST
    def open(self, name: str):
        return ManagedAccount.insert(name)

    @GET("kind")  # replaces Party.kind
    def kind(self):
        return "managed"

class ManagedAccountAPI(Stack(ManagedAccount)):
    @GET
    def summary(self):  # an endpoint of this surface only
        return {"total": Session.query(ManagedAccount).count()}

api = Stackemic(
    "accounts",
    stacks=[Stack(Account), ManagedAccountAPI],
    database=SQLite("accounts.db"),
    mode="dev",
    schema_management={"mode": "bootstrap"},
    policy_defaults={"auth": {"enabled": False, "required": False}},  # local demo only
)
app = api.app
```

```python title="call.py"
from app import app
from stackemic.tooling.testing.helpers import LifespanTestClient

with LifespanTestClient(app) as client:
    print(client.get("/accounts/kind").json())
    print(client.get("/managed_accounts/kind").json())
    print(client.post("/managed_accounts/open", json={"name": "Ada"}).json())
    print(client.get("/managed_accounts/summary").json())
    print(client.get("/accounts/summary").status_code)
```

`uv run python call.py` prints these lines between its log lines, on a new database:

```text
standard
managed
Ada
{'total': 1}
404
```

Each child publishes its routes under its own table name:

```text
Party                 kind
├─ Account            GET /accounts/kind              inherited
│                     POST /accounts/open
└─ ManagedAccount     GET /managed_accounts/kind      replaced
   │                  POST /managed_accounts/open
   └─ ...AccountAPI   GET /managed_accounts/summary   stack subclass
```

## Replace or remove an inherited endpoint

A child method with the same name takes the place of the parent method:



| In the child, `kind` has | Result for the child |
| --- | --- |
| The same decorator, `@GET("kind")` | Same route, child code |
| Another path, `@GET("sort")` | The route moves to `.../sort` |
| No decorator | No route |
| No definition | The parent method, on the child route base |



An inherited body runs as written. If it names `Account`, it uses the `accounts` table from the child route
too. In a shared base, put database work in a `@classmethod` that uses `cls`, as `insert` does, and call it
from an endpoint of each child.

## Add endpoints without changing the model

Subclass `Stack(Model)` for reports and workflows that belong to the API, not to the stored rows. Register
the subclass, as `app.py` does with `ManagedAccountAPI`.

Do not pass a stack to `Stack(...)`: subclass it. A subclass inherits its endpoints too. To publish one
more, replace `ManagedAccountAPI` in `stacks=[...]` with `ManagedAccountAdmin`:

```python
class ManagedAccountAdmin(ManagedAccountAPI):  # add to app.py, above api
    @GET
    def names(self):
        return [row.name for row in Session.query(ManagedAccount)]
```

```python
print(client.get("/managed_accounts/summary").json())  # in call.py
print(client.get("/managed_accounts/names").json())
```

```text
{'total': 2}
['Ada', 'Ada']
```

These counts are for a second run on the same `accounts.db`. Every stack method needs `self` as its first
parameter.

## Know what a child inherits



| From a base without `__tablename__` | Inherited |
| --- | --- |
| Fields, with length, `unique`, `default`, and foreign key | Yes |
| Endpoints | Yes |
| `__auth__`, `__route__`, and other class settings | Yes |
| `__indexes__`, `__constraints__` | **No.** Declare them on each child |



A child can take several such bases.

Do not subclass a model that has a table to store a second kind of row. The child table keeps the column
names but loses their lengths, `unique`, defaults, and foreign keys, so an insert fails.

## Fix an inheritance error



| You see | Why | Do this |
| --- | --- | --- |
| `NOT NULL constraint failed: managed_accounts.id` | The parent has a table, so the child lost the column default | Move the shared fields to a base without `__tablename__` |
| `Duplicate route transport: GET /...` | The child has no `__tablename__` of its own, or inherits `__route__` | Give each child its own table name and route |
| `ManagedAccountAPI.bad must declare `self` as its first parameter` | A stack method has another first parameter | Add `self` |



Next: put two models in one workflow with a hybrid stack
([Hybrid Stacks](03-hybrid-stacks.md)), or start from
[Build your first application: the task tracker](../02-tutorial/01-first-app.md).
