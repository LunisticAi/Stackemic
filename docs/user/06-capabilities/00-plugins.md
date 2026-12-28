# Plugins

A plugin adds behavior to the Stacks you already have: model fields, middleware, policies, or
startup work. Use one when several resources need the same behavior. Your endpoints and tables stay
yours.

## Add a behavior to a model

`SoftDelete` marks a row as deleted and keeps it. You pass the object in `plugins=[...]`, or the
class when the plugin needs no options. The
example needs `uv add 'stackemic[starlette]'` and `uv add --dev httpx`.

```python title="app.py"
from stackemic import BaseModel, POST, Session, Stack, Stackemic
from stackemic.databases import SQLite
from stackemic.plugins.soft_delete import SoftDelete
from stackemic.schema import Integer, Mapped, String, mapped_column

class Note(Stack(BaseModel)):
    __tablename__ = "notes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    title: Mapped[str] = mapped_column(String(200), nullable=False)

    @POST
    def add_and_delete(self, title: str):
        note = Note(title=title)
        Session.add(note)
        note.soft_delete()  # added by the plugin
        Session.flush()
        return {"id": note.id, "is_deleted": note.is_deleted}

api = Stackemic(
    "notes",
    stacks=[Note],
    database=SQLite(":memory:"),
    plugins=[SoftDelete()],
    mode="dev",
    policy_defaults={"auth": {"enabled": False, "required": False}},  # local demo only
    schema_management={"mode": "bootstrap"},
)
```

```python title="call.py"
from app import Note, api
from stackemic.tooling.testing.helpers import LifespanTestClient

with LifespanTestClient(api.app) as client:
    print(client.post("/notes/add_and_delete", json={"title": "Draft"}).json())

# the columns of the model, with the one that the plugin added
print([column.name for column in Note.__table__.columns])
```

`python call.py` prints these lines between its log lines:

```text
{'id': 1, 'is_deleted': True}
['id', 'title', 'created_at', 'updated_at', 'deleted_at']
```

`SoftDelete` added the `deleted_at` column, `soft_delete()`, `restore()` and `is_deleted`.
`BaseModel` itself gives `created_at` and `updated_at`.

An installed plugin turns on by itself when its defaults are enough, but **a default does not change
your models**: without `SoftDelete()`, `Note` has no `deleted_at` column.

## Pick a plugin

Import each class from `stackemic.plugins.<module>`. `uv add stackemic` installs seven plugins. Add
the others with `uv add <package>`.



| Class (module) | Package to add | Gives you |
| --- | --- | --- |
| [Audit](../07-plugins/01-audit.md): `Audit` (`audit`) | Included | `self.audit`, to record who changed what |
| [Auth](../07-plugins/02-auth.md): `Auth` (`auth`) | `stackemic-auth` | Signed-in users and permissions |
| [Cache](../07-plugins/03-caching.md): `Cache` (`caching`) | `stackemic-caching` | Reuse of the results of expensive reads |
| [Events](../07-plugins/04-events.md): `Events` (`events`) | Included | `self.events`, to notify your own code |
| [Idempotency](../07-plugins/05-idempotency.md): `Idempotency` (`idempotency`) | `stackemic-idempotency` | A safe retry for `idempotency=True` routes |
| [Logging](../07-plugins/06-logging.md): `Logging` (`logging`) | Included | Request logs and request IDs |
| [Middleware](../07-plugins/07-middleware.md): `Middleware` (`middleware`) | Included | Gzip responses, with `Middleware(compression=True)` |
| [RateLimit](../07-plugins/08-ratelimit.md): `RateLimit` (`ratelimit`) | Included | Rate limits, with a limiter that you supply |
| [SoftDelete](../07-plugins/10-soft_delete.md): `SoftDelete` (`soft_delete`) | Included | `deleted_at` and restore |
| [Telemetry](../07-plugins/11-telemetry.md): `Telemetry` (`telemetry`) | `stackemic-telemetry` | OpenTelemetry spans and metrics |
| [Timestamps](../07-plugins/12-timestamps.md): `Timestamps` (`timestamps`) | Included | `created_at` and `updated_at` on models that lack them |



[Push](../07-plugins/13-push.md) (`stackemic-push`) is not a `plugins=[...]` object. It is an
application that you merge into yours.

To give a plugin to one class only, turn one off, or list the state of each plugin, see
[Configure plugin activation and scope](../03-guides/01-plugin-activation.md).

## Choose a plugin or another building block



| You need | Use |
| --- | --- |
| The same behavior on several resources | A plugin |
| A companion table with its own endpoints | [Constellations](../05-composition/04-constellations.md) |
| A subsystem without a table, on the application's lifecycle | [Orbits](../05-composition/05-orbits.md) |
| A second application with its own identity | [Application Composition](../05-composition/06-application-composition.md) |
| HTTP, MCP or terminal access to your endpoints | [Adapters](01-adapters.md) |



## Fix a plugin that does nothing



| You see | Why | Do this |
| --- | --- | --- |
| No `deleted_at` column, and no error | Only the installed default is active | Pass `SoftDelete()` |
| `configuration-required` | The plugin needs your settings | Pass a configured object |
| An existing database lacks the new column | A plugin can change the stored structure | Migrate, see [Migrations and Recovery](../09-operate/04-migrations-and-recovery.md) |



## Next steps

- [Plugin contracts](../10-reference/16-plugin-contracts.md): what a plugin can contribute.
- `stackemic-extension-authoring`: the agent skill to write your own plugin.
