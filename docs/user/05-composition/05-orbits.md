# Orbits

An `Orbit` is a named bundle of Stacks, Factories, plugins and context that one
`Stackemic` application takes in. Use it to add a subsystem, such as audit or
reporting, that shares the database and runtime of that host.

## Add a subsystem with one Orbit

This application takes in an audit subsystem. Its endpoint reads its `Orbit` as `self.ctx.orbits.audit`.

```python title="app.py"
from stackemic import BaseModel, Orbit, POST, Stack, Stackemic
from stackemic.databases import SQLite

class AuditLog:
    def __init__(self):
        self.entries = []

    def write(self, message):
        self.entries.append(message)
        return len(self.entries)

log = AuditLog()

class AuditAPI(Stack(BaseModel)):
    @POST(auth=False)
    def record(self, message: str):
        audit = self.ctx.orbits.audit
        return {"entries": audit.log.write(message), "client": audit.agent}

audit = Orbit(
    "audit",
    stacks=(AuditAPI,),
    ctx=lambda request, **_: {"log": log, "agent": request.headers["user-agent"]},
    metadata={"owner": "platform"},
)

app = Stackemic("host-application", orbits=[audit], database=SQLite)
```

```python title="run.py"
from stackemic.tooling.testing.helpers import LifespanTestClient

from app import app

with LifespanTestClient(app) as client:
    response = client.post("/auditapi/record", json={"message": "hello"})
    print(response.status_code, response.json())

for entry in app.orbit_manifest:
    print(entry["slug"], entry["factory"], entry["metadata"])
```

`uv run python run.py` prints these lines, among the log lines:

```text
201 {'entries': 1, 'client': 'testclient'}
audit None {'owner': 'platform'}
```

The `Stackemic(..., orbits=[...])` list takes values that your source code writes.

## Use a packaged Orbit

`stackemic` installs four Orbits. Import one and pass it, as you do with a plugin:

```python
from stackemic.orbits.git import Git

api = Stackemic("notes", stacks=[Notes], orbits=[Git], database=SQLite)
```

An endpoint of `Notes` then calls `await self.ctx.orbits.git.current_branch()`.



| Orbit | Gives |
| --- | --- |
| [Work with Git](../06-capabilities/19-git-orbit.md) | `Git`: files, history, commits, branches, and worktrees of a repository |
| [Run commands](../06-capabilities/20-commands-orbit.md) | `Commands`: programs that run under one policy |
| [List workspace files](../06-capabilities/21-files-orbit.md) | `Files`: the files and folders of a workspace |
| [Find projects](../06-capabilities/22-projects-orbit.md) | `Projects`: the projects in a workspace |



An installed Orbit does nothing until the application passes it.

Each of the four works in one folder, the `project_root` of the application by default. `at(folder)`
returns its client for another folder in the same request. Here the folder `site` is a repository with
a `VERSION` file:

```python
@GET("site")
async def site(self) -> dict[str, object]:
    orbits = self.ctx.orbits
    graph = await orbits.projects.at("site").graph()
    return {
        "branch": await orbits.git.at("site").current_branch(),
        "files": list(await orbits.files.at("site").files()),
        "projects": [project.id for project in graph.projects],
        "version": (await orbits.commands.at("site").run(["cat", "VERSION"])).stdout.strip(),
    }
```

```text
{'branch': 'pages', 'files': ['VERSION'], 'projects': ['root'], 'version': '1.4.0'}
```

`at` accepts any folder that exists. Choose it in your code, never from the path of a caller.

## Generate Orbits from a catalog

When a registry, installed packages or workspace data decide the bundles, a Factory generates them
([Factories and Artefacts](05-factories.md)). Here it discovers one `reporting` extension, with a
Stack and a second Factory.

In `app.py`, import `SimpleNamespace`, `Artefact`, `Factory` and `GET`, then replace the last line:

```python
class StatusService:
    def status(self):
        return {"ready": True}

class ReportingAPI(Stack(BaseModel)):
    @GET(auth=False)
    def status(self):
        return self.ctx.orbits.reporting.status_service.status()

class ReportingResourceFactory(Factory):
    def load(self, ctx):
        return SimpleNamespace(resources=ctx["orbits"]["reporting"]["resources"])

    for resource in data.resources:
        class ReportingResource(Artefact(BaseModel)):
            __name__ = f"{resource.name}Report"

            @GET(auth=False)
            def describe(self):
                return {"report": resource.name}

class ExtensionCatalogFactory(Factory):
    def load(self):
        reporting = SimpleNamespace(
            slug="reporting",
            stacks=(ReportingAPI,),
            factories=(ReportingResourceFactory,),
            ctx={
                "status_service": StatusService(),
                "resources": [SimpleNamespace(name="daily"), SimpleNamespace(name="monthly")],
            },
        )
        return SimpleNamespace(extensions=[reporting])

    for extension in data.extensions:
        class ExtensionOrbit(Orbit):
            slug = extension.slug
            stacks = extension.stacks
            factories = extension.factories
            ctx = extension.ctx

app = Stackemic(
    "host-application",
    orbits=[audit],
    factories=[ExtensionCatalogFactory],
    database=SQLite,
)
```

```python title="run.py"
from stackemic.tooling.testing.helpers import LifespanTestClient

from app import app

with LifespanTestClient(app) as client:
    print(client.get("/reportingapi/status").json())
    print(client.get("/dailyreport/describe").json())
    print(client.get("/monthlyreport/describe").json())

print(app.orbits["reporting"].slug, list(app.orbits))
for entry in app.orbit_manifest:
    print(entry["slug"], entry["factory"], entry["stacks"])
```

```text
{'ready': True}
{'report': 'daily'}
{'report': 'monthly'}
reporting ['audit', 'reporting']
audit None ('AuditAPI',)
reporting ExtensionCatalogFactory ('ReportingAPI',)
```

Both kinds take the same path through startup and share one set of slugs.

## Read the context of an Orbit

An endpoint reads `self.ctx.orbits.<slug>`, as in
`self.ctx.orbits.reporting.status_service.status()`. The `ctx` of an Orbit, and
of the host, takes these forms:



| `ctx` | When it is read | What a Factory sees at startup |
| --- | --- | --- |
| `None` (default) | Never. | `{}` |
| Mapping | Each request gets it. | The mapping. |
| Callable that returns a mapping | Called on each request. | `{}`; it is not called. |



A callable receives the keyword arguments `request`, `route`, `payload`, `app`
and `request_ctx`. Accept `**_` for those that you do not use.

Lists and dictionaries in `ctx` are copied for each request, so an `append()` is
lost. Keep state in an object, such as `log`.

Once the application has any Orbit, static or generated, the host `ctx` cannot
define the key `orbits`. Without an Orbit, `self.ctx` gets no `orbits` key.

## Read the context in a Factory

`Factory.load()` runs before the database and requests exist, so it cannot use
`Session`, a request or an adapter. Declare `load(self, ctx)` to receive the
static mappings.



| Factory declared in | `ctx["orbits"]` holds |
| --- | --- |
| `Stackemic(factories=[...])` | Every direct Orbit, and the Orbits that earlier Factories generated. |
| `Orbit(factories=[...])` or a generated Orbit | The same, including the Orbit that declares it. |



The other keys of `ctx` are those of the static host mapping.

## Require another part of the application

An Orbit that needs another Orbit, a plugin, an adapter, or a runtime capability names it:

```python
from stackemic import Orbit, Requirement

reports = Orbit(
    "reports",
    stacks=(Reports,),
    requirements=(Requirement(kind="orbit", name="git", reason="Reports read the commit log"),),
)
```

Without `Git()` in `orbits=[...]`, the application does not start:

```text
Requirement missing for Orbit 'reports': orbit='git'. Reports read the commit log
```

Stackemic never adds the missing part itself. A Python package that the Orbit needs belongs in the
`dependencies` of its `pyproject.toml`.

## Know the startup order

All composition finishes before the database starts.

```text
 stacks= · orbits= · factories= · plugins= · ctx=
                    │
                    ▼
 take the Stacks, plugins and Factories of each direct Orbit
                    │
                    ▼
 expand one queued Factory ◀──────────────┐
                    │                     │
                    ▼                     │
 add its Stacks and Orbits, and queue ────┘
 the Factories of each new Orbit
                    │ queue empty
                    ▼
 database ▶ adapters ▶ plugins ▶ Stacks ▶ schema
```

Root Factories run first, in list order. A nested Factory can generate more
Orbits, but the chain of Factories cannot contain a cycle.

## Set the other fields

`plugins` adds plugins to the host. `disabled_plugins=(SecureHeaders(),)` turns a plugin off for the
whole host, and only a direct `Orbit(...)` value keeps it. The name `orbits` is reserved as a slug.

Every field, default and slug rule is in
[Constellation and Orbit Tables](../10-reference/09-constellation-and-orbit-tables.md). After startup, `app.orbits` maps each
slug to its frozen `Orbit`.

## Pick the right composition form



| You need | Use |
| --- | --- |
| A subsystem or package that shares the host runtime | `Orbit` |
| Resources generated from external data | `Factory` and `Artefact` |
| Companion rows for one primary model | `Constellation` |
| Runtime behavior, policies or lifecycle | Plugin |
| Its own database, adapters, project key or lifespan | A child application |



Add a child application with `Stackemic(..., apps=[...], apps_modes={...})`,
never inside an Orbit. A child does not see the Orbits of its root: pass them to
the function that builds it, as
[Application Composition](06-application-composition.md) shows.

## Change or remove an Orbit

An assembled application does not change its Orbits. Edit `orbits=[...]` or the discovery data, then
restart.

An Orbit can change plugins, routes and models, which needs a complete rebuild. So a Factory that
generates Orbits with `hotswap=True` stops the startup:

```text
FactoryExpansionError: ... generates Orbits and cannot use hotswap=True; ...
```

An Orbit does not rewrite routes, model names or table names, so keep them unique across the host. For
each startup error and its fix, see
[Constellation and Orbit Tables](../10-reference/09-constellation-and-orbit-tables.md).

## Next step

- Build one in the tutorial: [Give reporting its own Orbit](../02-tutorial/08-reporting-orbit.md).
- Add behavior to the host: [Plugins](../06-capabilities/00-plugins.md).
