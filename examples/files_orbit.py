"""Use the packaged ``Files`` Orbit: list and count the files of a workspace from endpoints."""

from __future__ import annotations

import asyncio
from collections import Counter
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory

from stackemic import GET, BaseModel, Stack, Stackemic
from stackemic.databases import SQLite
from stackemic.orbits.files import Files


class Workspace(Stack(BaseModel)):
    """Describe the files of the workspace."""

    __route__ = "workspace"

    @GET
    async def sources(self, folder: str = ".") -> list[str]:
        """List the files of a folder, without the installed packages."""
        return list(await self.ctx.orbits.files.files(folder, skip=["node_modules"]))

    @GET
    async def types(self) -> dict[str, int]:
        """Count the files of each type."""
        files = await self.ctx.orbits.files.files(skip=["node_modules"])
        return dict(Counter(PurePosixPath(file).suffix for file in files))


def build_api(workspace: Path) -> Stackemic:
    return Stackemic(
        "workspace",
        stacks=[Workspace],
        orbits=[Files(workspace)],
        database=SQLite,
        mode="dev",
        # Local demonstration without user accounts.
        policy_defaults={"auth": {"enabled": False, "required": False}},
    )


async def main() -> None:
    with TemporaryDirectory(prefix="stackemic-files-") as directory:
        for name in ("readme.md", "web/app.ts", "web/node_modules/lib/index.js", "api/app.py"):
            file = Path(directory, name)
            file.parent.mkdir(parents=True, exist_ok=True)
            file.touch()
        api = build_api(Path(directory))
        async with api.app.router.lifespan_context(api.app):
            workspace = api.astack(Workspace)
            print("web:", await workspace.sources(folder="web"))
            print("types:", await workspace.types())


if __name__ == "__main__":
    asyncio.run(main())
