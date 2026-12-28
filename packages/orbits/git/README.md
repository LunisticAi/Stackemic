# stackemic-git

Work with the Git repository of a workspace from the endpoints of a Stackemic application: files,
history, commits, branches, merges, and worktrees.

```bash
python -m pip install stackemic-git stackemic-starlette
```

```python
from stackemic import GET, BaseModel, Stack, Stackemic
from stackemic.databases import SQLite
from stackemic.orbits.git import Git


class Repository(Stack(BaseModel)):
    @GET("changed")
    async def changed(self) -> list[str]:
        return [entry.path for entry in await self.ctx.orbits.git.status()]


api = Stackemic("app", stacks=[Repository], orbits=[Git], database=SQLite)
```

It needs the `git` program. The application is not ready while the program is missing.
