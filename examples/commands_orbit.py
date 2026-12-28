"""Use the packaged ``Commands`` Orbit: run a program from an endpoint, under one policy."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from stackemic import GET, BaseModel, Stack, Stackemic
from stackemic.databases import SQLite
from stackemic.orbits.commands import CommandPolicy, CommandPolicyError, Commands


class Checks(Stack(BaseModel)):
    """Check the Python files of the workspace."""

    __route__ = "checks"

    @GET
    async def syntax(self, file: str) -> dict[str, bool | str]:
        """Compile one file and return the last line that Python wrote."""
        result = await self.ctx.orbits.commands.run([sys.executable, "-m", "py_compile", file])
        lines = result.stderr.strip().splitlines()
        return {"ok": result.ok, "message": lines[-1] if lines else "no errors"}

    @GET
    async def shell(self, script: str) -> str:
        """Run a shell script. The policy of this application refuses it."""
        result = await self.ctx.orbits.commands.run(["sh", "-c", script])
        return result.stdout


def build_api(workspace: Path) -> Stackemic:
    return Stackemic(
        "checks",
        stacks=[Checks],
        orbits=[Commands(workspace, policy=CommandPolicy(inline_scripts="refuse"), timeout=10)],
        database=SQLite,
        mode="dev",
        # Local demonstration without user accounts.
        policy_defaults={"auth": {"enabled": False, "required": False}},
    )


async def main() -> None:
    with TemporaryDirectory(prefix="stackemic-commands-") as directory:
        workspace = Path(directory)
        (workspace / "good.py").write_text("total = 1 + 1\n", encoding="utf-8")
        (workspace / "bad.py").write_text("total = 1 +\n", encoding="utf-8")
        api = build_api(workspace)
        async with api.app.router.lifespan_context(api.app):
            checks = api.astack(Checks)
            print("good.py:", await checks.syntax(file="good.py"))
            print("bad.py:", await checks.syntax(file="bad.py"))
            try:
                await checks.shell(script="echo hello")
            except CommandPolicyError as error:
                print("shell:", error)


if __name__ == "__main__":
    asyncio.run(main())
