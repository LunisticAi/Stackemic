# Models and fields

A model is one class that declares a table: its columns, defaults, and relationships. Stackemic reads it
to create the table, check request values, and type the generated schemas and clients. Declare a field
once, and do not repeat its type on the endpoint.

## Declare a model and use it

`Stack(BaseModel)` makes the class a model and a set of endpoints at the same time.

```python title="app.py"
from typing import Literal, Optional

from stackemic import BaseModel, Session, Stack, Stackemic
from stackemic.databases import SQLite
from stackemic.schema import Mapped, String, mapped_column

class Ticket(Stack(BaseModel)):
    """Handle support tickets."""

    __tablename__ = "tickets"

    title: Mapped[str] = mapped_column(String(80), nullable=False, doc="One-line summary.")
    status: Literal["open", "done"] = "open"
    urgent: bool = False
    assignee: Optional[str] = None

    def post(self, title, status="open"):
        ticket = Ticket(title=title, status=status)
        Session.add(ticket)
        Session.commit()
        return ticket

api = Stackemic(
    "helpdesk",
    stacks=[Ticket],
    database=SQLite("helpdesk.db"),
    mode="dev",
    policy_defaults={"auth": {"enabled": False, "required": False}},
)
```

```python title="try.py"
from stackemic.tooling.testing.helpers import LifespanTestClient
from app import api

with LifespanTestClient(api.app) as client:
    r = client.post("/tickets", json={"title": "Printer"})
    ticket = r.json()
    print(r.status_code, ticket["status"], ticket["urgent"], ticket["assignee"])
    print(list(ticket))
    r = client.post("/tickets", json={"title": "Printer", "status": "lost"})
    print(r.status_code, r.json()["detail"]["details"]["errors"][0]["message"])
```

`uv run python try.py` prints these three lines, among the log lines:

```text
201 open False None
['title', 'status', 'urgent', 'assignee', 'id', 'created_at', 'updated_at']
422 Value is not one of the declared choices
```

The parameters `title` and `status` have the names of fields, so they take the field types. The tutorial
[Build your first application: the task tracker](../02-tutorial/01-first-app.md) builds a full application.

## Anatomy of a model-backed stack

| Part of `Ticket` | What it does |
| --- | --- |
| `Stack(BaseModel)` | Makes a table and a Stack that can publish routes |
| Class docstring | Describes the whole Stack. `__docs__` (a string, or `summary` and `description`) replaces it |
| `__tablename__` | Names the table and the route `/tickets`. A table needs it |
| Annotations and `mapped_column` | Columns, request types, and schema types |
| `post(self, ...)` | An endpoint. Its docstring describes the operation. `self` is the request, not a row |
| `stacks=[Ticket]` | Publishes the routes in one application |

The class docstring goes to the generated client stack catalog. It can also be the help of the CLI root
or of a top-level CLI group: see [Endpoint projections](../10-reference/13-endpoint-projections.md).

## Choose the column types

A bare annotation is enough. It gives a `NOT NULL` column, unless it is `Optional`.

| Annotation | Column |
| --- | --- |
| `str`, `Literal[...]` | `VARCHAR(255)` |
| `int`, `float`, `bool` | `INTEGER`, `FLOAT`, `BOOLEAN` |
| `datetime`, `date`, `time` | `DATETIME`, `DATE`, `TIME` |
| `dict`, `list`, `set`, `tuple` | `JSON` |
| `bytes` | `BLOB` |
| `Decimal`, `UUID` | `NUMERIC`, `VARCHAR(36)` |
| `Optional[X]` | The column of `X`, nullable |

The database selects how a `UUID` field is stored. SQLite stores `VARCHAR(36)` text, and a database
with a native UUID type uses that type. Your code reads and writes `uuid.UUID` values on each of them,
and a JSON response sends them as text. In `mapped_column(...)`, use `UUIDType()` from
`stackemic.schema` for the same storage. For a type that only one database has, declare its SQLAlchemy
type in `mapped_column(...)`.

For a length, an index, a foreign key, or another option, use `Mapped[...] = mapped_column(...)`. The
annotation gives what `mapped_column(...)` leaves open:

| Declaration | Column |
| --- | --- |
| `title: Mapped[str] = mapped_column(String(200))` | `VARCHAR(200) NOT NULL` |
| `note: Mapped[str \| None] = mapped_column(String(200))` | `VARCHAR(200)`, accepts `NULL` |
| `rank: Mapped[int] = mapped_column()` | `INTEGER NOT NULL` |

An explicit `nullable=` always wins.

Import the declaration helpers from `stackemic.schema`. They are the SQLAlchemy objects:

| Group | Names |
| --- | --- |
| Declarations | `Mapped`, `mapped_column`, `relationship`, `Column`, `MetaData`, `func` |
| Types | `String`, `Text`, `Integer`, `BigInteger`, `SmallInteger`, `Float`, `Boolean`, `Date`, `DateTime`, `Enum`, `JSON` |
| Constraints | `ForeignKey`, `PrimaryKeyConstraint`, `UniqueConstraint`, `CheckConstraint`, `ForeignKeyConstraint` |

`Model` and `StackemicModel`, from `stackemic`, are other names for `BaseModel`.

## Keep or replace the identity and timestamps

Every model gets these columns from `BaseModel`:

| Field | Value |
| --- | --- |
| `id` | UUID string, primary key |
| `created_at` | UTC time of the insert |
| `updated_at` | UTC time of the last change |

Declare a timestamp field again to replace it. Declare `id` to choose another key. The nearest
declaration decides: the model first, then its base models, then `BaseModel`.

| Declaration | Column | Value of a new row |
| --- | --- | --- |
| No `id` | Text | Stackemic generates a UUID string |
| `id: int` | Integer | The database numbers the rows |
| `id: UUID` | UUID | Stackemic generates a `uuid.UUID` |
| `id: str` | Text | You set it; a save without a value raises `ValueError` |
| `mapped_column(..., primary_key=True, default=...)` | The type that you declare | Your default |

- A key with another name, such as `username`, replaces `id` when it has `primary_key=True`.
- When your model declares `id` and an unrelated mixin adds a key, the two form one composite key.
- A table that a node network replicates needs a text `id`:
  [Node Network](../06-capabilities/15-node-network.md).

Your fields come first in the table, in declaration order, then the inherited columns. A field that you
declare again keeps your position.

## Set a default

In `Ticket`, `urgent: bool = False` is a default. `Ticket(title="Printer").urgent` is `False` at once,
and generated schemas mark the field as optional.

| You write | Result |
| --- | --- |
| A `bool`, `int`, `float`, or `str` value | Applied in Python on construction and insert; no SQL `DEFAULT` |
| `Optional[str] = None` | A nullable column with no default |
| `mapped_column(JSON, default=list)` | Required for lists and other values |
| `mapped_column(server_default=func.now())` | The database sets the value |

## Limit a field to some values

Annotate the field with `Literal[...]`, as `Ticket` does. Another value answers `422`:

```python
status: Literal["open", "done"] = "open"
```

`__enums__ = {"status": ["open", "done"]}` adds the choices, with optional labels, to schemas. It does
not reject other values on write. If an unknown value is stored, the next read of the row answers `500`.

## Document a field

`doc=` on a column describes the field everywhere an endpoint parameter binds to it: CLI `--help`, MCP
input schemas, and OpenAPI. These are the request body properties of `POST /tickets` in the OpenAPI document of the
[Swagger](../08-adapters/05-swagger.md) adapter:

```json
{"status": {"default": "open", "enum": ["open", "done"], "type": "string"}, "title": {"description": "One-line summary.", "type": "string"}}
```

The first non-blank of `doc`, `comment`, and an `Annotated` `description` wins. Code comments and the
database are never read. For a parameter that is not a field, see
[Endpoints](02-endpoints.md).

## Hide a field from responses

Add to `Ticket`:

```python
    internal_note: str = "vip"

    __serialization_exclude__ = {"internal_note"}
```

The `POST` answer has no `internal_note`, and the column is stored. The setting takes a name, or a set,
list, or tuple of names. Subclasses add their names to the inherited ones.

## Relate two models

Assign `relationship(...)` with no annotation. A relationship is not a field, so it is not in payloads or
generated schemas. Add to `app.py`, with `ForeignKey` and `relationship` from `stackemic.schema`:

```python
class Author(Stack(BaseModel)):
    __tablename__ = "authors"

    name: str
    books = relationship(
        "Book", back_populates="author", cascade="all, delete-orphan", passive_deletes=True
    )

    def post(self, name):
        author = Author(name=name, books=[Book(title="Notes")])
        Session.add(author)
        Session.commit()
        return author

    def get(self):
        return [{"name": a.name, "books": [b.title for b in a.books]} for a in Session.query(Author)]

class Book(Stack(BaseModel)):
    __tablename__ = "books"

    title: str
    author_id: Mapped[str] = mapped_column(
        ForeignKey("authors.id", ondelete="CASCADE"), nullable=False
    )
    author = relationship("Author", back_populates="books")
```

With `stacks=[Author, Book]`, `POST /authors` with `{"name": "Ada"}` saves both rows. `GET /authors` then
answers:

```json
[{"name": "Ada", "books": ["Notes"]}]
```

`delete-orphan` deletes a book that you remove from the list. `passive_deletes=True` with `ondelete` lets
the database cascade. You can also assign a relationship after both classes exist, before registration.

## Share fields between models

Put the fields in a `BaseModel` subclass with no `__tablename__`:

```python
class Audited(BaseModel):  # shared fields only
    owner: str = "system"

class Note(Audited):
    __tablename__ = "notes"

    text: str
```

Register `stacks=[Stack(Note)]`. The table has `owner`, `text`, `id`, `created_at`, and `updated_at`.
With `base_model=Audited` on `Stackemic(...)`, every persisted model must subclass `Audited`.

To write endpoints on the class, use `class Note(Stack(BaseModel), Audited)`, in that order, or
`class Note(Stack(Audited))`. Each table of the app gets the fields of the base model in both forms.

### Choose the id of every model

Declare `id` once in the shared base. Each model inherits it, and one model can still declare its own:

```python title="ids.py"
from uuid import UUID, uuid4

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from stackemic import BaseModel
from stackemic.schema import Mapped, String, mapped_column

class AppModel(BaseModel):
    id: UUID

class Invoice(AppModel):
    __tablename__ = "invoices"
    title: str

class Customer(AppModel):
    __tablename__ = "customers"
    id: Mapped[str] = mapped_column(
        String(40), primary_key=True, default=lambda: f"cus_{uuid4().hex}"
    )
    name: str

engine = create_engine("sqlite://")
for model in (Invoice, Customer):
    model.__table__.create(engine)

with Session(engine) as session:
    invoice, customer = Invoice(title="March"), Customer(name="Ada")
    session.add_all([invoice, customer])
    session.commit()
    print(type(invoice.id).__name__, customer.id[:4])
```

```text
UUID cus_
```

## Give a subclass its own table

A subclass with its own `__tablename__` gets a second table. The table keeps each inherited column as
the parent declares it: length, default, uniqueness, and foreign key.

```python
class ArchivedTicket(Ticket):
    __tablename__ = "archived_tickets"

    reason: str

Session.add(ArchivedTicket(title="Old printer", reason="Replaced"))
```

`archived_tickets` has the columns of `Ticket` and `reason`. A new `Ticket` never appears in it.

Give each model its own table name. Two unrelated models with one `__tablename__` share one table with
the columns of both, and Stackemic warns at the second class.

## Look up the class settings



| Setting | Effect | Details |
| --- | --- | --- |
| `__tablename__` | Table name and default route | this page |
| `__route__` | Route name that differs from the table | [Model Metadata](../10-reference/02-model-metadata.md) |
| `__enums__` | Declared choices and labels | [Model Metadata](../10-reference/02-model-metadata.md) |
| `__constraints__` | Named table constraints | [Model Metadata](../10-reference/02-model-metadata.md) |
| `__indexes__` | Lookup and unique indexes | [Model Metadata](../10-reference/02-model-metadata.md) |
| `__serialization_exclude__` | Fields left out of responses | above |
| `__docs__` | Description of the class | above |
| `__namespace__` | Name of the model on a composed primary | [Constellations](../05-composition/04-constellations.md) |
| `__auth__`, `__validation__`, `__events__`, `__audit__`, `__policies__` | Request policies | [Policies](../06-capabilities/06-request-policies.md) |
| `__rate_limit__` | Call limits | [Rate Limiting](../06-capabilities/07-rate-limiting.md) |
| `__resilience__` | Timeouts and retries | [Route Resilience](../06-capabilities/08-route-resilience.md) |
| `__network__` | Data scope between nodes | [Node Network](../06-capabilities/15-node-network.md) |
| `__tenant_key__` | Field that holds the tenant | [Auth](../07-plugins/02-auth.md) |
| `__embedded__`, `__vector__` | Vector indexing | [Add vector retrieval](../06-capabilities/04-vectors.md) |



For keyed JSON state, inherit from `AccumulatorModel`:
[Model Metadata](../10-reference/02-model-metadata.md).

## Fix a model error

| You see | Why | Do this |
| --- | --- | --- |
| `TypeError: Field 'x' uses a mutable default list; ...` | Rows would share one object | `mapped_column(JSON, default=list)` |
| `TypeError: Field 'x' uses a plain default of type Decimal; ...` | No JSON form | `mapped_column(<type>, default=...)` |
| `TypeError: FIELD_PARAM_TYPE_MISMATCH: ...` | A parameter annotation differs from the field | Remove it, or make it match |
| `... cannot be resolved (name 'Book' is not defined)` | `Mapped[list["Book"]]` before `Book` | Drop the annotation |
| `RuntimeError: runtime cache generation failed: Failed to build model catalog export payload.` | A `Mapped[...]` annotation on a relationship | Drop the annotation |
| `... references unknown field ...` | A constraint or index names no column | Correct the name |

To read what Stackemic compiled, call `get_config()`. On a Stack class, `models` holds the fields:

```python
from app import Ticket

for field in list(Ticket.get_config().models.values())[0].fields[:4]:
    print(field.name, field.required, field.description)
```

```text
title True One-line summary.
status False None
urgent False None
assignee False None
```

## Next step

Publish operations on the model with [Endpoints](02-endpoints.md). Then save and query rows
with [Session and Database](03-session-and-database.md).
