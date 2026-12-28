"""Use the packaged ``Projects`` Orbit with ``Files``: list what each project owns."""

from __future__ import annotations

import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory

from stackemic import GET, BaseModel, Stack, Stackemic
from stackemic.databases import SQLite
from stackemic.orbits.files import Files
from stackemic.orbits.projects import Marker, Projects


class Monorepo(Stack(BaseModel)):
    """Describe a folder that holds several projects."""

    __route__ = "monorepo"

    @GET
    async def projects(self) -> list[str]:
        """List the projects."""
        graph = await self.ctx.orbits.projects.graph()
        return [project.id for project in graph.projects]

    @GET
    async def owner(self, path: str) -> str | None:
        """Return the project that owns a path."""
        graph = await self.ctx.orbits.projects.graph()
        project = graph.project_for(path)
        return project.id if project else None

    @GET
    async def files(self, project: str) -> list[str]:
        """List the files of one project, without the projects inside it."""
        graph = await self.ctx.orbits.projects.graph()
        return list(await self.ctx.orbits.files.within(graph.scope(project)).files())


def build_api(workspace: Path) -> Stackemic:
    return Stackemic(
        "monorepo",
        stacks=[Monorepo],
        orbits=[Projects(workspace, marker=Marker.file("pyproject.toml")), Files(workspace)],
        database=SQLite,
        mode="dev",
        # Local demonstration without user accounts.
        policy_defaults={"auth": {"enabled": False, "required": False}},
    )


async def main() -> None:
    with TemporaryDirectory(prefix="stackemic-projects-") as directory:
        for name in ("pyproject.toml", "readme.md", "api/pyproject.toml", "api/app.py"):
            file = Path(directory, name)
            file.parent.mkdir(parents=True, exist_ok=True)
            file.touch()
        api = build_api(Path(directory))
        async with api.app.router.lifespan_context(api.app):
            monorepo = api.astack(Monorepo)
            print("projects:", await monorepo.projects())
            print("owner of api/app.py:", await monorepo.owner(path="api/app.py"))
            print("files of root:", await monorepo.files(project="root"))


if __name__ == "__main__":
    asyncio.run(main())
