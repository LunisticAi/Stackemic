# `stackemic.core.models`

Model definition and endpoint metadata extraction layer.

## What this package provides
- `BaseModel` (`base.py`)
  - subclass processing (`__init_subclass__`)
  - field extraction and SQLAlchemy mapping
  - endpoint registration from decorators and root verbs
  - default inherited `id`, `created_at`, and `updated_at` fields
  - model config emission
- `AccumulatorModel` (`accumulator.py`)
  - reusable `BaseModel` subclass for keyed JSON-object accumulation
  - inherited default identity/timestamps plus `key`, `payload_json`, and `version`
  - row-instance helpers: `payload()`, `replace_payload(...)`, and `patch_payload(...)`
- HTTP decorators (`decorators.py`)
  - `GET`, `POST`, `PATCH`, `PUT`, `DELETE`, `OPTIONS`, `TRACE`, `UPDATE`
  - decorator metadata with policies/options/docs payload
- Field helpers (`fields.py`)
  - field annotation extraction and optional/type unwrapping
- Enum helpers (`enums.py`)
  - `__enums__` parsing and validation support
- ORM mapper (`orm.py`)
  - SQLAlchemy registry/table mapping (`map_model`)
  - Python type → SQLAlchemy type conversion
  - named `__constraints__` declarations and named/composite `__indexes__`

## DX contract
- Endpoints are context-style methods (`self` is required as first parameter).
- `self` is request-scoped context, not a model instance.
- Endpoint bodies should use `from stackemic import Session`.
- Model-field endpoint parameters can be untyped, repeat the exact value type,
  or use compatible request-only `T | None = None`; `BaseModel` fields retain
  persisted value-type and SQL-nullability authority, and other widening fails
  app construction.
- External endpoint parameters keep concrete Python annotations; postponed annotations are
  resolved independently before route metadata is built.

## Supported model shapes
Use `BaseModel` for persisted tables and reusable model bases.
- Persisted table models: `BaseModel` subclasses with concrete `__tablename__`.
- Reusable unmapped bases: `BaseModel` subclasses without concrete `__tablename__`.
- Route-only stacks: `Stack(BaseModel)` surfaces with no `__tablename__`.
- Stack-backed tables: `Stack(BaseModel)` with concrete `__tablename__`.

Concrete `BaseModel` classes inherit a UUID string `id` plus `created_at` and `updated_at` timestamps. Any model or reusable base can declare `id` with another type; the nearest declaration decides the key.
`Stackemic()` uses this public `BaseModel` by default. If an app needs a customized base, define an app-local subclass first and pass that same class as `base_model=...`.

SQLite's complete table-constraint surface is available at model declaration time:
`PrimaryKeyConstraint`, `UniqueConstraint`, `CheckConstraint`, and
`ForeignKeyConstraint` belong in `__constraints__`; `nullable=False` supplies the fifth
constraint family, `NOT NULL`, at column level. Explicit table constraints must be named.
`__indexes__` accepts field tuples or `{fields, name, unique}` mappings. Both constraints and
indexes support single- and multi-column shapes and are attached before ORM mapping.

```python
from stackemic import AccumulatorModel, BaseModel, Stack, GET, Stackemic
from stackemic.databases import SQLite


class User(Stack(BaseModel)):
    __tablename__ = "users"
    name: str


class BaseUser(BaseModel):
    name: str


class WorkflowState(Stack(AccumulatorModel)):
    __tablename__ = "workflow_state"
    project_root: str

    def mark_running(self):
        self.patch_payload({"state": "running"})
        return self.payload()


app = Stackemic("app", stacks=[User, WorkflowState], database=SQLite("app.db"), mode="dev")


class AppBaseModel(BaseModel):
    tenant_id: str


class TenantUser(Stack(AppBaseModel)):
    __tablename__ = "tenant_users"
    name: str


tenant_app = Stackemic(
    "tenant-app",
    stacks=[TenantUser],
    database=SQLite("tenant.db"),
    base_model=AppBaseModel,
    mode="dev",
)


class RouteSurface(Stack(BaseModel)):
    @GET
    def ping(self):
        return {"ok": True}

class UsersTable(Stack(BaseModel)):
    __tablename__ = "users"
    name: str

    @GET
    def list(self):
        return [{"id": 1, "name": "ok"}]


class Ping(Stack(BaseModel)):
    @GET
    def ping(self):
        return {"ok": True}
```

Identity is not synthesized by hidden ORM fallback. The old implicit primary-key table synthesis remains removed; identity comes from the declared base-model contract. Reusable base fields are mapped into concrete subclasses, so shared bases can define common persisted columns without each subclass repeating them.
