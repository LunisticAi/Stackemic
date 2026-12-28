# Constellation and Orbit tables

Look up the fields and errors of `Orbit(...)`, and the table-name placeholders of a Constellation. A
Constellation adds a companion table to one model. An Orbit adds a bundle of stacks to an application.

## See both in one application

```python title="app.py"
from stackemic import BaseModel, Constellation, GET, Orbit, Session, Stack, Stackemic
from stackemic.databases import SQLite
from stackemic.schema import Integer, Mapped, mapped_column

class User(BaseModel):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)

class Versions(Constellation):
    __tablename__ = "{primary_table}_versions"

    @GET(auth=False)
    def count(self):
        return {"versions": Session.query(Versions).count()}

class Audit(Stack(BaseModel)):
    @GET(auth=False)
    def owner(self):
        return self.ctx.orbits.audit["owner"]

api = Stackemic(
    "tables",
    stacks=[Stack(User, Versions)],
    orbits=[Orbit("audit", stacks=(Audit,), ctx={"owner": "platform"})],
    database=SQLite("tables.db"),
    mode="dev",
    schema_management={"mode": "bootstrap"},
)
app = api.app
```

```python title="call.py"
from app import Versions, api, app
from stackemic.tooling.testing.helpers import LifespanTestClient

with LifespanTestClient(app) as client:
    print(client.get("/users_versions/count").json())  # an endpoint of the companion
    print(client.get("/audit/owner").json())  # an endpoint of the Orbit

print(Versions.__tablename__)
print([column.name for column in Versions.__table__.columns])
print(sorted(route.path for route in api.config.routes))
print(api.orbit_manifest[0]["slug"], api.orbit_manifest[0]["stacks"])
```

`uv run python call.py` prints these lines between its log lines:

```text
{'versions': 0}
platform
users_versions
['id', 'created_at', 'updated_at']
['/audit/owner', '/users_versions/count']
audit ('Audit',)
```

## Set the fields of an Orbit



| Field | Default | Meaning |
| --- | --- | --- |
| `slug` | required | Context name (`self.ctx.orbits.<slug>`) and manifest identity. |
| `stacks` | `()` | Stack classes added to the host. |
| `factories` | `()` | Factory classes that the host expands, with the Orbit context. |
| `plugins` | `()` | Plugins, or plugin classes that need no options. The host initializes them. |
| `disabled_plugins` | `()` | Plugins, or plugin classes, that the whole host turns off. |
| `requirements` | `()` | `Requirement` values: the adapters, plugins, Orbits, and runtime capabilities that the Orbit needs. |
| `ctx` | `None` | Mapping, or callable that returns a mapping on each request. |
| `metadata` | `{}` | Mapping kept in `orbit_manifest`. |



A slug matches `^[a-z][a-z0-9_-]*$` and is not `orbits`. A generated Orbit, a nested `class X(Orbit)`
in a Factory, takes every field except `disabled_plugins`, which it drops without an error. Lists become
tuples, and the `ctx` and `metadata` mappings are copied (the objects inside are not).

## Name a companion table

The `__tablename__` of a Constellation is a template that the primary model fills:



| Placeholder | For `class User` with table `users` |
| --- | --- |
| `{primary_table}` | `users`: the `__tablename__` of the primary. |
| `{primary}` or `{main}` | `user`: the class name in lower case. |
| `{primary_name}` | `User`: the class name. |



One Constellation class belongs to one primary. Another placeholder, such as `{table}`, raises
`KeyError: 'table'`. For namespaces and Constellation errors, see
[Constellations](../05-composition/04-constellations.md).

## Fix an error of an Orbit

`Orbit(...)` checks `slug`, `ctx`, and `metadata` at construction. The other errors come from
`Stackemic(...)` or a request.



| You see | Why | Do this |
| --- | --- | --- |
| `ValueError: Orbit slug must start with a lowercase letter, ...` | Bad or reserved slug. | Rename it. |
| `TypeError: Orbit ctx must be a mapping, callable provider, or None.` | Wrong `ctx` type. | Use one of those. |
| `TypeError: Orbit metadata must be a mapping.` | Wrong `metadata` type. | Use a mapping. |
| `TypeError: orbits= expects Orbit instances, got str.` | Another value is in `orbits=`. | Pass `Orbit(...)`. |
| `FactoryExpansionError: Composition contains duplicate Orbit slug 'a'.` | Two Orbits share a slug. | Make slugs unique. |
| `FactoryExpansionError: Factory generated duplicate Orbit slug 'a'.` | One Factory repeats a slug. | Make slugs unique. |
| `TypeError: Orbit 'a' factories must contain Factory subclasses, ...` | Another value is in `factories`. | Pass the class. |
| `TypeError: plugins=: Region needs code. Write Region(code=...).` | A class that needs an option. | Pass an object. |
| `RuntimeError: Requirement missing for Orbit 'a': ...` | A required part is absent. The message names it and the reason. | Add the part. |
| `FactoryExpansionError: Factory cycle detected: Loop -> Loop.` | A Factory generates itself. | Break the chain. |
| `... generates Orbits and cannot use hotswap=True; ...` | Orbits cannot hotswap. | Remove `hotswap`. |
| `... uses refreshable=True and generates Orbits; ...` | Orbits cannot refresh. | Remove `refreshable`. |
| `... uses refreshable=True and is generated by 'Orbit a'; ...` | A nested Factory cannot refresh. | Declare it in `Stackemic(factories=[...])`. |
| `ValueError: Stackemic ctx uses the reserved 'orbits' key when Orbits are configured.` | The host `ctx` has `orbits`. | Rename the key. |
| `ValueError: Duplicate route transport: GET /r/x` | Two Stacks claim one route. | Rename one; an Orbit adds no prefix. |
| A request answers 500 `internal_error` | A `ctx` callable returned no mapping, or lacks a keyword argument. | Return a mapping and accept `**_`. |



## Related guides

- Constellations: [Constellations](../05-composition/04-constellations.md).
- Orbits, context, and startup order: [Orbits](../05-composition/05-orbits.md).
