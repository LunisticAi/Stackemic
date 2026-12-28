# stackemic-commands

Run programs in the workspace of a Stackemic application, under one policy.

```bash
python -m pip install stackemic-commands stackemic-starlette
```

```python
from stackemic import GET, BaseModel, Stack, Stackemic
from stackemic.databases import SQLite
from stackemic.orbits.commands import Commands


class Tools(Stack(BaseModel)):
    @GET("version")
    async def version(self) -> str:
        result = await self.ctx.orbits.commands.run(["git", "--version"], check=True)
        return result.stdout.strip()


api = Stackemic("app", stacks=[Tools], orbits=[Commands()], database=SQLite)
```
