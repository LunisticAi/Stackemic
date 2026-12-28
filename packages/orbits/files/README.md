# stackemic-files

List the files and folders of a workspace from the endpoints of a Stackemic application. In a Git
repository, it leaves out what Git ignores.

```bash
python -m pip install stackemic-files stackemic-starlette
```

```python
from stackemic import GET, BaseModel, Stack, Stackemic
from stackemic.databases import SQLite
from stackemic.orbits.files import Files


class Sources(Stack(BaseModel)):
    @GET("all")
    async def all(self) -> list[str]:
        return list(await self.ctx.orbits.files.files(skip=["node_modules"]))


api = Stackemic("app", stacks=[Sources], orbits=[Files], database=SQLite)
```
