# Model metadata

Class variables set the table, route, choices, and policies of a model.
Fields: [Models and Fields](../04-basics/01-models-and-fields.md).

```python title="app.py"
from sqlalchemy.exc import IntegrityError
from stackemic import POST, BaseModel, Session, Stack, Stackemic
from stackemic.databases import SQLite
from stackemic.errors import ConflictError
from stackemic.schema import CheckConstraint, Mapped, String, UniqueConstraint, mapped_column

class Ticket(Stack(BaseModel)):
    __tablename__ = "tickets"
    __route__ = "issues"  # the URL name; the table stays "tickets"
    __enums__ = {"status": ["open", {"done": {"label": "Done"}}]}
    __constraints__ = [
        UniqueConstraint("code", name="uq_tickets_code"),
        CheckConstraint("status IN ('open', 'done')", name="ck_tickets_status"),
    ]
    __indexes__ = [
        ("status",),
        {"fields": ["status", "code"], "name": "ix_tickets_board"},
    ]

    code: Mapped[str] = mapped_column(String(8))
    status: str = "open"

    @POST(auth=False)
    def create(self, code: str, status: str):
        Session.add(Ticket(code=code, status=status))
        try:
            Session.flush()  # the unique constraint runs here
        except IntegrityError:
            raise ConflictError("Code is taken") from None
        return {"code": code, "status": status}

api = Stackemic("tickets", stacks=[Ticket], database=SQLite(":memory:"), prefix="/api")
```

```python title="call.py"
from app import Ticket, api
from stackemic.tooling.testing.helpers import LifespanTestClient

with LifespanTestClient(api.app) as client:
    # a new ticket, an unknown status, a used code
    for code, status in [("T-1", "open"), ("T-2", "lost"), ("T-1", "done")]:
        r = client.post("/api/issues/create", json={"code": code, "status": status})
        print(r.status_code, r.json().get("detail", {}).get("message") or r.json())

(model,) = Ticket.get_config().models.values()  # the compiled model
print(model.route_base, model.enums)
table = Ticket.__table__  # named constraints and indexes
print(sorted(str(x.name) for x in table.constraints | table.indexes if x.name))
```

```text title="Output of python call.py (stdout)"
201 {'code': 'T-1', 'status': 'open'}
422 'lost' is not among the defined enum values. Enum name: status_enum. Possible values: open, done
409 Code is taken
issues {'status': {'open': {'label': 'Open'}, 'done': {'label': 'Done'}}}
['ck_tickets_status', 'ix_tickets_board', 'ix_tickets_status', 'pk_tickets', 'uq_tickets_code']
```

## Every class setting



| Setting | Value and effect | Details |
| --- | --- | --- |
| `__tablename__` | Table name; routes are `<prefix>/tickets` by default | `app.py` |
| `__route__` | Route name; the table stays the same | `app.py` |
| `__enums__` | Dict of field to choices | Below |
| `__constraints__` | List of named table constraints | Below |
| `__indexes__` | List of indexes | Below |
| `__serialization_exclude__` | Field name or names left out of responses; subclasses add theirs | [Models and Fields](../04-basics/01-models-and-fields.md) |
| `__docs__` | String, or `summary` and `description`. Replaces the docstring | [Models and Fields](../04-basics/01-models-and-fields.md) |
| `__namespace__` | Name on a composed primary. Default: snake_case class name without `Model` or `Constellation` | [Constellations](../05-composition/04-constellations.md) |
| `__tenant_key__` | Column name of the tenant; needs a `tenant_scope` | [Endpoint Context](../04-basics/07-endpoint-context.md) |
| `__auth__` | `False`, `True`, or `{"permissions": [...]}` | [Policies](../06-capabilities/06-request-policies.md) |
| `__validation__`, `__events__`, `__audit__` | `True`, `False`, or a mapping | [Policies](../06-capabilities/06-request-policies.md) |
| `__policies__` | Several policies in one mapping | [Policies](../06-capabilities/06-request-policies.md) |
| `__rate_limit__` | `"10/min"`, `False`, or a mapping | [Rate Limiting](../06-capabilities/07-rate-limiting.md) |
| `__resilience__` | Boolean, or `enabled`, `timeout_seconds`, `max_concurrency` | [Route Resilience](../06-capabilities/08-route-resilience.md) |
| `__network__` | Default `"local"`; `"owner"` or `"multi_writer"` sends rows to other nodes | [Node Network](../06-capabilities/15-node-network.md) |
| `__embedded__` | Text of an embedded column's index | [Add vector retrieval](../06-capabilities/04-vectors.md) |
| `__vector__`, `__source__`, `__source_ids__` | Vector model: index settings, source model, and its key fields | [Add vector retrieval](../06-capabilities/04-vectors.md) |



For one policy key, later layers win: `policy_defaults`, then class settings (base class, then
subclass), then decorator options.

## Declare choices

`__enums__` declares the allowed values of a field. A field takes a list of strings and
`{value: {"label": ...}}` mappings, or an `enum.Enum` class. Clients and generated artifacts read
the values and their labels.

A write with another value is refused before it reaches the database. The endpoint answers 422
with the code `invalid_enum_value`, and nothing is stored.



| Operation | Checked |
| --- | --- |
| `Session.add(Ticket(status="closed"))` | Yes |
| `insert(Ticket)` and `update(Ticket)`, also with many rows | Yes |
| `select(Ticket).where(Ticket.status == "closed")` | No: it finds no row |
| The same filter with `bindparam("status")` | Yes; `bindparam("status", type_=String)` is not checked |
| A field with its own column, such as `mapped_column(String(32))` | No: the values are only published |



The values are text. Annotate the field with `str` or a `StrEnum`. Another type, such as `int` or
a plain `Enum`, and invalid enum metadata fail application construction. To refuse a value at the
request, before the endpoint runs, annotate the parameter with `Literal[...]`.

## Add table constraints

Use `__constraints__` for named `PrimaryKeyConstraint`, `UniqueConstraint`, `CheckConstraint`,
and `ForeignKeyConstraint` rules, also over several columns. For one column, use
`mapped_column(unique=True)`. A foreign key reads
`ForeignKeyConstraint(["group_id"], ["groups.id"], name="fk_group", ondelete="CASCADE")`.

A violation that your endpoint does not catch answers `500`. Flush and raise `ConflictError`, as
in `app.py`.

## Add indexes

A tuple entry gets the name `ix_<table>_<fields>`. A mapping entry takes `fields`, `name`,
and `unique` (default `False`), as in `app.py`.

Write `("status",)`, not `"status"`. A parent class passes no
`__indexes__` or `__constraints__` on.

## Keep keyed JSON state

`AccumulatorModel` stores one JSON object per key, plus `BaseModel` `id` and
timestamps. In `app.py`, add this code
and pass `stacks=[Ticket, Workflows]`.
The model has its own class: `Stack(AccumulatorModel)` does not create its columns.

```python
from stackemic import POST, AccumulatorModel, Session, Stack

class WorkflowState(AccumulatorModel):
    __tablename__ = "workflow_state"

class Workflows(Stack(WorkflowState)):
    @POST(auth=False)
    def run(self, key: str):
        row = Session.query(WorkflowState).filter_by(key=key).one_or_none()
        if row is None:
            row = WorkflowState(key=key)
            Session.add(row)
        row.patch_payload({"state": "running"})
        return {"payload": row.payload(), "version": row.version}
```

```python
# in call.py, inside the with block
for _ in range(2):  # create the key, then update it
    print(client.post("/api/workflow_state/run", json={"key": "nightly"}).json())
```

```text
{'payload': {'state': 'running'}, 'version': 1}
{'payload': {'state': 'running'}, 'version': 2}
```



| Member | Meaning |
| --- | --- |
| `key`, `payload_json`, `version` | Unique `String(255)`, required; JSON text, default `"{}"`; integer, default `0` |
| `row.payload()` | The payload as a dict; `ValueError` if the text is not a JSON object |
| `row.replace_payload(mapping)` | Replaces it and adds 1 to `version` |
| `row.patch_payload(mapping)` | Updates keys and adds 1 to `version` |



Call them on a row, not on an endpoint's `self`. A non-mapping raises `TypeError`.

## Read the compiled model

`Ticket.get_config().models` holds specs with `.fields`, `.enums`, `.route_base`, and
`.to_dict()`. On a plain `BaseModel` class, `get_config()` returns a dict.

## Fix a construction error

The metadata errors are `RuntimeError: SQLAlchemy mapping failed for ...`, with:



| Message contains | Do this |
| --- | --- |
| `... in __constraints__ must declare a non-empty name.` | Add `name=` |
| `references unknown field 'x'.` | Fix the field name |
| `__constraints__ supports ... values.` | Use one of the four types |
| `Each __indexes__ entry must be a field list/tuple or a mapping ...` | Write `("x",)` |
| `supports only fields, name, and unique` | Remove other keys |
| `duplicate constraint name` or `duplicate index name` | Remove or rename one |



`TypeError: FIELD_PARAM_TYPE_MISMATCH` means a parameter and its field have different types.
