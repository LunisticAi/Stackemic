# stackemic-projects

Find the projects of a workspace by a marker file, and the project that owns a path.

```bash
python -m pip install stackemic-projects stackemic-starlette
```

```python
from stackemic import GET, BaseModel, Stack, Stackemic
from stackemic.databases import SQLite
from stackemic.orbits.projects import Marker, Projects


class Monorepo(Stack(BaseModel)):
    @GET("projects")
    async def projects(self) -> list[str]:
        graph = await self.ctx.orbits.projects.graph()
        return [project.id for project in graph.projects]


api = Stackemic(
    "app",
    stacks=[Monorepo],
    orbits=[Projects(marker=Marker.file("pyproject.toml"))],
    database=SQLite,
)
```
