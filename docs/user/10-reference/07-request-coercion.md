# Request coercion

Stackemic converts and checks request values from your type annotations before your method runs. The return annotation gives the response schema.

## Declare a constraint once

```python title="app.py"
from __future__ import annotations

from typing import Annotated

from pydantic import BaseModel as PydanticModel, Field
from stackemic import GET, POST, BaseModel, Session, Stack, Stackemic
from stackemic.databases import SQLite
from stackemic.schema import Integer, Mapped, String, mapped_column
from stackemic.tooling.testing.helpers import LifespanTestClient

class NewItem(PydanticModel):
    name: str = Field(min_length=1, max_length=20, pattern="^[a-z]+$")
    count: int = Field(default=1, ge=1, le=500)
    note: str | None = None

class Item(Stack(BaseModel)):
    __tablename__ = "items"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(20))
    count: Mapped[int] = mapped_column(Integer)

    @POST(auth=False)
    def add(self, item: NewItem) -> Item:
        row = Item(name=item.name, count=item.count)
        Session.add(row)
        Session.flush()
        return row

    @GET("/{id}", auth=False)
    def read(self, id: int) -> Item | None:
        return Session.get(Item, id)

    @GET(auth=False)
    def page(self, limit: Annotated[int, Field(ge=1, le=100)] = 50) -> list[Item]:
        return Session.query(Item).limit(limit).all()

app = Stackemic("shop", stacks=[Item], database=SQLite(":memory:")).app

if __name__ == "__main__":
    with LifespanTestClient(app) as client:
        for body in ({"name": "bolt", "count": "3"}, {"name": "Bolt!", "count": 0}):
            answer = client.post("/items/add", json={"item": body}).json()
            if "detail" in answer:
                print([error["field"] for error in answer["detail"]["details"]["errors"]])
            else:
                print(answer["name"], answer["count"])
        print(client.get("/items/page", params={"limit": 0}).json()["detail"]["code"])
```

```bash
python app.py
```

```text
bolt 3
['item.name', 'item.count']
request_validation_failed
```

Request checks, OpenAPI and generated clients read the same declarations: defaults, ranges, patterns, lengths, literals, nullability, nested models and the Pydantic extra-field policy.

## Put constraints in a Pydantic model



| Where you declare the constraint | Checked |
| --- | --- |
| A `Field` of a Pydantic model (body, or JSON in the query string) | Always |
| `Annotated[int, ...]` on a query or path parameter | Yes, the text is converted first |
| `Annotated[...]` on a plain parameter whose value already has the type: any `str`, a JSON number or list | **No**, the value is accepted |



For cross-field, domain or external checks, use `validation_policy`: [Stackemic Constructor](01-stackemic-constructor.md).

## Allow a missing or null value

Add to `app.py`, and pass `stacks=[Item, Node]`:

```python
from typing_extensions import NotRequired, Required, TypedDict
from stackemic import PATCH

class State(TypedDict):
    model: str

class Envelope(TypedDict):
    optional: NotRequired[State | None]  # may be absent or null
    required: Required[State]  # must be present, not null

class Dashboard(PydanticModel):
    envelope: Envelope

class Node(Stack(BaseModel)):
    @PATCH(auth=False)
    def move(self, parent_id: str | None = None) -> dict[str, str | None]:
        return {"parent_id": parent_id}

    @POST(auth=False)
    def show(self, board: Dashboard) -> dict:
        return dict(board.envelope)
```

```python
for body in ({"parent_id": "p1"}, {"parent_id": None}, {}):
    print(body, "->", client.patch("/node/move", json=body).json())
for envelope in ({"required": {"model": "a"}}, {"required": {"model": "a"}, "optional": None}, {}):
    response = client.post("/node/show", json={"board": {"envelope": envelope}})
    print(response.status_code, response.json().get("detail", {}).get("code", "ok"))
```

```text
{'parent_id': 'p1'} -> {'parent_id': 'p1'}
{'parent_id': None} -> {'parent_id': None}
{} -> {'parent_id': None}
201 ok
201 ok
422 request_validation_failed
```

`str | None` and `Optional[str]` mean the same, also in OpenAPI and generated clients. In a `TypedDict`, `Required` and `NotRequired` set whether the key must be present, and `| None` sets whether its value can be `null`. Use a `TypedDict` as a model field, not as the type of a parameter.

## Declare the response with a model

A registered model is a response type, so you need no separate response class.



| Return annotation | OpenAPI schema |
| --- | --- |
| `Item` | `#/components/schemas/Item` |
| `Item \| None` | `anyOf` of that reference and `null` |
| `list[Item]` | Array of that reference |
| `dict[str, Item]` | Object whose values are that reference |
| `"list[Item]"`, or postponed with `from __future__ import annotations` | Same as unquoted |



The schema component keeps required fields, nullability, arrays, JSON mappings, enum values, date-time formats, inherited fields and custom primary keys. Generated TypeScript methods return the model type, not `unknown`.

## Fix a refused request



| You see | Why | Do this |
| --- | --- | --- |
| 422 `request_validation_failed` | A value breaks its type or constraint, or query JSON is malformed (`json_invalid`) | Fix the field in `details.errors` |
| 422 `invalid_json` | The body is not valid JSON | Send a JSON object |
| 422 `missing_required_parameters` | A required value is absent | Send it |
| 422 `validation_failed` | "Unknown body fields." or "Unknown query parameters." | Remove the field |
| 422 `request_transport_mismatch` | A value is in the wrong place, such as a body field in the query | Move it |
| 422 `unsupported_request_annotation` | The parameter type has no validator. The application still starts | Use a type that Pydantic supports |
| 403 `permission_denied` | Authentication runs first, so no field details are shown | Sign in |
| `ExportMetadataError: Unsupported return annotation` | OpenAPI or client generation cannot describe the return type. In development mode, startup stops | Return a model or a JSON-compatible type |



## Related guides

- [Request Contracts](../04-basics/04-request-contracts.md): where each value comes from.
- [Group tasks into projects](../02-tutorial/05-project-task-hybrid.md): input checks in a full application.
