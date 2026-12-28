# Collection Endpoints

A collection endpoint reads or writes many rows in one call: a bulk create, a filtered list, an
export. You write each one as a method. Stackemic adds no `bulk_*`, `batch_*` or `stream_*`
route, and generated clients contain only your routes.

## Create and list many rows

The example needs `uv add 'stackemic[starlette]'` and `uv add --dev httpx`.

```python title="app.py"
from typing import Literal

import pydantic

from sqlalchemy.exc import IntegrityError

from stackemic import BaseModel, GET, POST, Session, Stack, Stackemic
from stackemic.databases import SQLite
from stackemic.errors import ConflictError
from stackemic.query import filter_by, paginate, sort_by
from stackemic.schema import Integer, Mapped, String, mapped_column

class NewUser(pydantic.BaseModel):
    email: str

class User(Stack(BaseModel)):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    email: Mapped[str] = mapped_column(String(255), nullable=False, unique=True)

    @POST
    def create_many(self, items: list[NewUser]):
        rows = [User(email=item.email) for item in items]
        Session.add_all(rows)
        try:
            Session.flush()  # write now, so a duplicate fails here
        except IntegrityError:
            raise ConflictError("an email already exists")
        return [row.id for row in rows]

    def get(self, contains: str = "", sort: Literal["id", "email", "-email"] = "id", page: int = 1):
        query = Session.query(User)
        if contains:
            query = filter_by(query, email__contains=contains)
        result = paginate(sort_by(query, sort), page=page, per_page=2)
        body = result.to_dict()
        body["items"] = [row.email for row in result.items]
        return body

api = Stackemic(
    "directory",
    stacks=[User],
    database=SQLite("directory.db"),
    mode="dev",
    schema_management={"mode": "bootstrap"},
    policy_defaults={"auth": {"enabled": False, "required": False}},  # local demo only
)
app = api.app
```

```python title="call.py"
from app import app
from stackemic.tooling.testing.helpers import LifespanTestClient

def show(response):
    body = response.json()
    detail = body.get("detail") if isinstance(body, dict) else None
    print(response.status_code, detail["code"] if detail else body)

def users(*emails):
    return {"items": [{"email": email} for email in emails]}

with LifespanTestClient(app) as client:
    url = "/users/create_many"
    show(client.post(url, json=users("ada@x.io", "bob@y.io", "cy@x.io")))
    show(client.post(url, json=users("dee@x.io", "ada@x.io")))  # one duplicate
    page = client.get("/users?contains=x.io&sort=-email").json()
    print(page["items"], page["pagination"]["total"])  # no dee@x.io
```

`python call.py` prints, between its log lines:

```text
201 [1, 2, 3]
409 conflict
['cy@x.io', 'ada@x.io'] 2
```

## Write all rows or none

Each request runs in one transaction. It commits when your method returns and rolls back when the
method raises. So the second call stored no row, not even `dee@x.io`.

```text
request ─▶ begin ─▶ your method ─┬─ returns ─▶ commit     201
                                 └─ raises ──▶ rollback   409
```

Stackemic does not turn a constraint violation into a `409`: an uncaught duplicate answers `500`.

## Accept a list in a query string

Add to `User`:

```python
    @GET
    def by_ids(self, ids: list[int]):
        rows = Session.query(User).filter(User.id.in_(ids)).order_by(User.id)
        return [row.email for row in rows]
```

```text
GET /users/by_ids?ids=1         ["ada@x.io"]
GET /users/by_ids?ids=1&ids=3   ["ada@x.io","cy@x.io"]
```

One value arrives as a list too.

## Page, filter and sort

`get` in `app.py` uses three helpers from `stackemic.query`:



| Helper | Use | Limits |
| --- | --- | --- |
| `filter_by(query, email__contains="x")` | Filter. Suffixes such as `__ne`, `__gt`, `__in`, `__isnull` | Unknown field raises `ValueError` |
| `sort_by(query, "-email,id")` | Sort. `-` means descending | Unknown field raises `ValueError` |
| `paginate(query, page=1, per_page=20)` | One page and a total | `per_page` is capped at `max_per_page=100` |



Type caller input, as `sort: Literal[...]` does, so that a wrong value answers `422` and not `500`.
`result.to_dict()` holds `items` and `pagination`. All options are in [Query Helpers](../04-basics/06-query-helpers.md).

## Follow a list that changes

A cursor marks a row, so inserts do not shift pages. Add to `User`, and import
`Annotated`, `select` and `cursor_paginate`:

```python
    @GET
    def feed(self, cursor: str | None = None,
             limit: Annotated[int, pydantic.Field(ge=1, le=100)] = 2):
        result = cursor_paginate(
            select(User).order_by(User.email),  # the pages follow this order
            session=Session.require_bound(),
            cursor=cursor,
            limit=limit,
        )
        body = result.to_dict()
        body["items"] = [row.email for row in result.items]
        return body
```

```text
GET /users/feed                  items ada@x.io, bob@y.io   has_more true
GET /users/feed?cursor=<next>    items cy@x.io
```

`<next>` is `pagination.next_cursor` of the first answer.

## Commit in stages

Call `Session.commit()` only when each part may stay. Add to `User`:

```python
    @POST
    def import_each(self, items: list[NewUser]):
        for item in items:
            Session.add(User(email=item.email))
            try:
                Session.commit()  # durable from here
            except IntegrityError:
                raise ConflictError("an email already exists")
```

Sending `eve@x.io` and then the existing `ada@x.io` answers `409`, and `eve@x.io` stays stored.

## Stream a large collection

`@STREAM` sends each yielded value as a server-sent event. Add to `User`, and import `STREAM`:

```python
    @STREAM
    @GET
    def export(self):
        for row in Session.query(User).order_by(User.id).yield_per(500):
            yield {"email": row.email}
```

```text
GET /users/export

data: {"email": "ada@x.io"}

data: {"email": "bob@y.io"}
...
```

See [Streaming and WebSockets](09-streaming-and-websockets.md).

## Fix a refused call



| You see | Why | Do this |
| --- | --- | --- |
| `422 missing_required_parameters` | The body has no `items` | Send `{"items": [...]}` |
| `422 invalid_body_shape` | The body is a bare array | Use `{"items": [...]}` |
| `422 request_validation_failed` | An item or a typed value is wrong | Fix the field in `details.errors` |
| `422 validation_failed` | A query parameter or body field is unknown | Remove it |
| `422 invalid_cursor` | The cursor is damaged or from another sort | Start without a cursor |
| `413 payload_too_large` | The body exceeds `max_body_bytes`, default 1048576 | Send smaller batches or raise it |
| `500` | An uncaught database error or a helper `ValueError` | Catch it, or type the input |



For custom SQL, pass parameterized SQLAlchemy statements to `Session.execute`. In a tenant context, raw
SQL raises `PermissionError`, because Stackemic cannot limit it to the tenant.
