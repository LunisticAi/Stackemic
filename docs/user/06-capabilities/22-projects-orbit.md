# Find projects

The `Projects` Orbit finds the projects in a workspace by a marker file, and tells which project owns a
path. Use it for a repository that holds several projects. `stackemic` installs it. It works when you
pass it.

```text
project_root/                 id      owns
├── pyproject.toml            root    pyproject.toml, readme.md
├── readme.md
└── api/
    ├── pyproject.toml        api     api/pyproject.toml, api/app.py
    └── app.py
```

## List what each project owns

```python title="app.py"
from stackemic import GET, BaseModel, Stack, Stackemic
from stackemic.databases import SQLite
from stackemic.orbits.files import Files
from stackemic.orbits.projects import Marker, Projects

class Monorepo(Stack(BaseModel)):
    """Describe a folder that holds several projects."""

    __route__ = "monorepo"

    @GET("projects")
    async def projects(self) -> list[str]:
        """List the projects."""
        graph = await self.ctx.orbits.projects.graph()
        return [project.id for project in graph.projects]

    @GET("owner")
    async def owner(self, path: str) -> str | None:
        """Return the project that owns a path."""
        graph = await self.ctx.orbits.projects.graph()
        project = graph.project_for(path)
        return project.id if project else None

    @GET("files")
    async def files(self, project: str) -> list[str]:
        """List the files of one project, without the projects inside it."""
        graph = await self.ctx.orbits.projects.graph()
        return list(await self.ctx.orbits.files.within(graph.scope(project)).files())

api = Stackemic(
    "monorepo",
    stacks=[Monorepo],
    orbits=[Projects(marker=Marker.file("pyproject.toml")), Files],
    database=SQLite,
)
```

For the folder above, the endpoints return:

```text
projects()                 ['root', 'api']
owner(path="api/app.py")   'api'
files(project="root")      ['pyproject.toml', 'readme.md']
```

`examples/projects_orbit.py` runs this application without user accounts. By default, an endpoint needs a signed-in user.

## Declare a project

A declared project needs no marker, and it can have its own id, order, tags, and metadata:

```python
from stackemic.orbits.projects import Marker, Projects, ProjectSpec

Projects(
    marker=Marker.file("pyproject.toml"),
    projects=[
        ProjectSpec("web", id="site", order=1, tags=("frontend",)),
        ProjectSpec("old", enabled=False),
    ],
)
```

A disabled project does not count: its files belong to the project around it.

## Declare projects during a request

```text
Projects(projects=..., discover=...)   ─▶  graph()                      the declared options
                                       ─▶  graph(projects=, discover=)  other values, for this call only
```

`graph(projects=, discover=)` replaces the options of `Projects(...)` for one call. Here a file of the
repository names the projects:

```python
import asyncio
import json

@GET("declared")
async def declared(self) -> list[str]:
    file = await self.ctx.orbits.git.root() / "projects.json"
    text = await asyncio.to_thread(file.read_text)
    specs = [ProjectSpec(path) for path in json.loads(text)]
    graph = await self.ctx.orbits.projects.graph(projects=specs, discover=False)
    return [project.id for project in graph.projects]
```

With `["web"]` in `projects.json`, an application that has the `Git` and `Projects` Orbits returns:

```text
['root', 'web']
```

An empty list means no declared project. A call without these arguments uses the options again.

## Read the graph

`await self.ctx.orbits.projects.graph()` returns a `ProjectGraph`:



| Member | Gives |
| --- | --- |
| `projects`, `enabled` | All projects, or the enabled ones. |
| `project(id)` | One project. An unknown id raises `ProjectNotFoundError`. |
| `project_for(path)` | The project that owns a path, or `None`. |
| `nested(id)` | The projects inside a project. |
| `scope(id, include_nested=, paths=)` | A `PathScope` for `files.within(...)` or `git.within(...)`. |



## Know how the search works

- The root project is the nearest folder with the marker: the workspace, or a folder above it.
- The search goes down from the root and stops at each project that it finds.
- It does not enter `node_modules`, or a folder that starts with a dot. `skip=` replaces the first rule.
- The default marker is `.git`. `Marker.directory(".tool")` and `Marker("a/b.json")` also work.
- `discover=False` keeps only the root and the declared projects.
- Two projects with one id or one folder, or a project outside the root, raise
  `ProjectConfigurationError`.

`Projects(endpoints=True)` publishes `GET /projects` and `GET /projects/owner`. A script can use
`SyncProjectClient(".", marker=...)`.
