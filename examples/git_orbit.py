"""Use the packaged ``Git`` Orbit: commit a note and read its history from endpoints."""

from __future__ import annotations

import asyncio
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from stackemic import GET, POST, BaseModel, Stack, Stackemic
from stackemic.databases import SQLite
from stackemic.orbits.git import Git


class Notes(Stack(BaseModel)):
    """Text files that Git keeps."""

    __route__ = "notes"

    @POST
    async def save(self, name: str, text: str, message: str) -> str:
        """Write a note and commit it."""
        git = self.ctx.orbits.git
        file = Path(name).name  # Without folders, a note cannot leave the repository.
        (await git.root() / file).write_text(text, encoding="utf-8")
        commit = await git.commit(message, paths=[file])
        return commit.id

    @GET
    async def history(self, name: str) -> list[str]:
        """List the commits of a note, newest first."""
        return [commit.subject for commit in await self.ctx.orbits.git.log(name)]

    @GET
    async def before(self, name: str) -> str | None:
        """Return the text of a note before its last commit."""
        text = await self.ctx.orbits.git.read_file(name, "HEAD~1")
        return text.decode() if text is not None else None

    @GET
    async def branches(self) -> dict[str, str | None]:
        """Return the branch of the workspace and of the repository in its folder ``drafts``."""
        git = self.ctx.orbits.git
        return {folder: await git.at(folder).current_branch() for folder in (".", "drafts")}


def new_repository(folder: Path, branch: str = "main") -> Path:
    """Create an empty repository. An application normally works in one that exists."""
    for command in (
        ["init", "--quiet", f"--initial-branch={branch}"],
        ["config", "user.name", "Ada"],
        ["config", "user.email", "ada@example.com"],
    ):
        subprocess.run(["git", *command], cwd=folder, check=True)
    return folder


def build_api(workspace: Path) -> Stackemic:
    return Stackemic(
        "notes",
        stacks=[Notes],
        orbits=[Git(workspace)],
        database=SQLite,
        mode="dev",
        # Local demonstration without user accounts.
        policy_defaults={"auth": {"enabled": False, "required": False}},
    )


async def main() -> None:
    with TemporaryDirectory(prefix="stackemic-git-") as directory:
        workspace = new_repository(Path(directory))
        (workspace / "drafts").mkdir()
        new_repository(workspace / "drafts", branch="draft")
        api = build_api(workspace)
        async with api.app.router.lifespan_context(api.app):
            notes = api.astack(Notes)
            await notes.save(name="todo.txt", text="Buy milk\n", message="Add milk")
            await notes.save(name="todo.txt", text="Buy milk, bread\n", message="Add bread")

            print("history:", await notes.history(name="todo.txt"))
            print("before:", repr(await notes.before(name="todo.txt")))
            print("branches:", await notes.branches())


if __name__ == "__main__":
    asyncio.run(main())
