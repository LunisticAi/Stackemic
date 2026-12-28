# Constellations

A Constellation adds a companion table, with its endpoints, to one model. Use it for rows that belong to
it, such as versions or tags. For a model that stands on its own, use a hybrid stack
([Hybrid Stacks](03-hybrid-stacks.md)).

## Give a model a companion table

This application keeps each earlier email of a user. `User` owns the `users` table, and its companion
`Versions` owns `user_versions`.

```python title="app.py"
from stackemic import BaseModel, Constellation, GET, PATCH, POST, Session, Stack, Stackemic
from stackemic.databases import SQLite
from stackemic.errors import ValidationError
from stackemic.schema import ForeignKey, Integer, Mapped, String, mapped_column

class Versions(Constellation):
    __tablename__ = "user_versions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False)
    email: Mapped[str] = mapped_column(String(255), nullable=False)

    def record(self, user_id: int, email: str):  # no decorator: no route
        Session.add(Versions(user_id=user_id, email=email))

    @GET("for_user/{user_id}")
    def for_user(self, user_id: int):
        rows = Session.query(Versions).filter(Versions.user_id == user_id)
        return [row.email for row in rows.order_by(Versions.id)]

class User(Stack(BaseModel, Versions)):  # User has a companion table
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    email: Mapped[str] = mapped_column(String(255), nullable=False)

    @POST
    def register(self, email: str):
        Session.add(User(email=email))

    @PATCH("{user_id}/email")
    def change_email(self, user_id: int, email: str):
        user = Session.get(User, user_id)
        Versions.record(self, user_id=user_id, email=user.email)  # keep the old one
        if "@" not in email:
            raise ValidationError("email needs an @")
        user.email = email
        return Versions.for_user(self, user_id=user_id)

api = Stackemic(
    "accounts",
    stacks=[User],
    database=SQLite("accounts.db"),
    mode="dev",
    schema_management={"mode": "bootstrap"},
    policy_defaults={"auth": {"enabled": False, "required": False}},  # local demo only
)
app = api.app
```

Use it from HTTP and from Python:

```python title="call.py"
from app import User, api, app
from stackemic.tooling.testing.helpers import LifespanTestClient

with LifespanTestClient(app) as client:
    client.post("/users/register", json={"email": "ada@old.example"})

    # Change the email: the old one goes to the companion table.
    ok = client.patch("/users/1/email", json={"email": "ada@new.example"})
    print(ok.status_code, ok.json())

    # A refused change leaves no row in the companion table.
    bad = client.patch("/users/1/email", json={"email": "oops"})
    print(bad.status_code, bad.json()["detail"]["message"])

    # Read the companion over HTTP, then from Python.
    print(client.get("/user_versions/for_user/1").json())
    print(api.stack(User).versions.for_user(user_id=1))
```

`python call.py` prints, between log lines:

```text
200 ['ada@old.example']
422 email needs an @
['ada@old.example']
['ada@old.example']
```

```text
class User(Stack(BaseModel, Versions))
   ├─▶ tables   users, user_versions
   ├─▶ routes   /users/...  and  /user_versions/...
   └─▶ Python   api.stack(User).versions.for_user(...)
```

Declare and filter the foreign key yourself: Stackemic adds neither. A companion table gets `id`,
`created_at`, and `updated_at` if you do not declare them. Without `__tablename__`, a companion has routes
and no table.

## Call the companion



| From | Call | Companion route policies |
| --- | --- | --- |
| An HTTP client | `GET /user_versions/for_user/1` | Checked |
| Python, outside a request | `api.stack(User).versions.for_user(user_id=1)` | Checked |
| An endpoint of `User` | `Versions.for_user(self, user_id=1)` | **Not checked** |



A call from an endpoint runs in the caller's transaction, so the refused email `oops` left no row. It does
not convert argument types.

## Protect companion routes

`__auth__` on `User` does **not** protect the routes of `Versions`. Set it on the companion:

```text
__auth__ = {"required": True}       on Versions
GET   /user_versions/for_user/1     403 without a login
PATCH /users/1/email                200, with the history
```

Companion routes also take `policy_defaults` of `Stackemic(...)` and method options such as
`permissions=[...]`. Protect the calling endpoint too
([Policies](../06-capabilities/06-request-policies.md)).

## Attach one shape to several models

Use `Stack(User, UserNote)` to attach a companion to a model class that already exists. The model is then
the **primary** of the companion, and two more things work: `{primary_table}` in the table name, and the
`User.user_note` namespace in endpoints.

One Constellation class belongs to one primary. Put the shared columns in a base class, then write one
subclass for each model:

```python title="notes.py"
from stackemic import BaseModel, Constellation, POST, Session, Stack, Stackemic
from stackemic.databases import SQLite
from stackemic.schema import Integer, Mapped, String, mapped_column
from stackemic.tooling.testing.helpers import LifespanTestClient

class Note(Constellation):  # the shared columns; no table of its own
    body: Mapped[str] = mapped_column(String(255), nullable=False)

class UserNote(Note):
    __tablename__ = "{primary_table}_notes"  # becomes users_notes

    @POST("write")
    def write(self, body: str):
        Session.add(UserNote(body=body))
        return body

class DocumentNote(Note):
    __tablename__ = "{primary_table}_notes"  # becomes documents_notes

    @POST("write")
    def write(self, body: str):
        Session.add(DocumentNote(body=body))
        return body

class User(BaseModel):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)

    @POST
    def register(self):
        Session.add(User())
        return User.user_note.write(body="registered")  # the namespace of the companion

class Document(BaseModel):
    __tablename__ = "documents"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)

api = Stackemic(
    "notes",
    stacks=[Stack(User, UserNote), Stack(Document, DocumentNote)],
    database=SQLite("notes.db"),
    mode="dev",
    schema_management={"mode": "bootstrap"},
    policy_defaults={"auth": {"enabled": False, "required": False}},  # local demo only
)

if __name__ == "__main__":
    with LifespanTestClient(api.app) as client:
        print(client.post("/users/register").json())
        for path in ("/users_notes/write", "/documents_notes/write"):
            print(client.post(path, json={"body": "hi"}).status_code, path)
```

`python notes.py` prints, between log lines:

```text
registered
201 /users_notes/write
201 /documents_notes/write
```

Put endpoints on the subclasses: in an endpoint, `self` is the request context, not the class. The other
table-name placeholders are in [Constellation and Orbit Tables](../10-reference/09-constellation-and-orbit-tables.md).

## Change the namespace name

The default is the class name in snake case, without a final `Model` or `Constellation`: `TaskTagModel`
gives `task_tag`. `__namespace__ = "history"` sets another.

No field, method, or other companion of the primary can use the name. These names are reserved: `app`,
`request`, `route_spec`, `session`, `current_user`, `transaction`, `jobs`, `job`, `events`, `audit`.
`Stack(..., namespace_collision_policy=...)` decides what happens then:



| Value | Name taken, such as `versions` | Reserved name, such as `audit` |
| --- | --- | --- |
| `"error"` (default, also for unknown values) | `RuntimeError` | `RuntimeError` |
| `"fallback"` | `versions_ns`, `versions_ns_2`, with a warning | `audit_model`, with a warning |
| `"skip"` | No namespace; the routes stay | No namespace; the routes stay |



## Look up every option



| You write | Effect |
| --- | --- |
| Fields, `__indexes__`, `__constraints__` | The companion table, part of the application schema |
| `@GET`, `@POST`, and other endpoint decorators | Routes of the primary's application, also in its generated clients and DevTools |
| `@job`, `@network` | Jobs and network tasks of the stack |
| `__route__` | Route base instead of the table name |
| `__auth__`, `__rate_limit__`, and other class settings | Policies of the companion routes |
| `get_primary()`, `get_tablename()` | Primary model, and filled table name (the template before composition) |
| `Stack(User, constellations=[Versions])` | Same as `Stack(User, Versions)` |
| `Constellation_factory(User, Versions)` | Fills table names only; publishes no routes, so use `Stack` |



## Fix a composition error



| You see | Why | Do this |
| --- | --- | --- |
| `namespace alias 'versions' already exists` | The primary uses the name | Set `__namespace__` or a collision policy |
| `namespace alias 'audit' is reserved` | Reserved name | Set `__namespace__` or `namespace_collision_policy` |
| `Stack primary must be a BaseModel subclass` | A companion is the first argument | Put the model first |
| `constellations[0] must be a Constellation subclass` | A model is in `constellations=` | Pass it as a positional argument |
| `KeyError: 'owner'` | Unknown placeholder `{owner}` | Use a listed placeholder |
| `Duplicate route transport: GET /users_notes/...` | One class is on two primaries | Write one subclass for each |
| `Endpoint id '...' names two routes` | Two companions share class and method names | Rename one |
| `requires an active endpoint context` | `User.user_note` is called outside a request | `api.stack(Stack(User, UserNote)).user_note.write(body="x")` |
| A table named `None_versions` | `{primary_table}` in a stack over `BaseModel` | Use a literal name |
| Two companions write to one table, with no error | Same table name | Give each its own name |
| Two primaries use one table, with no error | One class without routes is on both | Write one subclass for each |



A companion shares the database and lifecycle of its application. For a separate part, see
[Orbits](05-orbits.md) or
[Application Composition](06-application-composition.md).

Next: [Constellation and Orbit Tables](../10-reference/09-constellation-and-orbit-tables.md).
