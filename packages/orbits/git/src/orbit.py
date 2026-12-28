"""The Git Orbit."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from stackemic.orbits import RequiredProgram, WorkspaceOrbit, WorkspaceSource
from stackemic.orbits.commands import Commands

from .client import GitClient


class Git(WorkspaceOrbit):
    """Gives endpoints ``self.ctx.orbits.git``.

    Git runs under the policy and the limits of the ``Commands`` Orbit when the application has
    one, and under the default policy otherwise.
    """

    client_type = GitClient
    worktrees: str | Path | None

    def __init__(
        self,
        workspace: WorkspaceSource | None = None,
        *,
        worktrees: str | Path | None = None,
        endpoints: bool = False,
        write_endpoints: bool = False,
    ) -> None:
        """Create the Orbit.

        Args:
            workspace: A folder, or a function that gets the request and returns a folder. The
                default is the ``project_root`` of the application.
            worktrees: The folder that holds the worktrees. A relative folder starts at the
                workspace, which is the default.
            endpoints: Publish the endpoints that read.
            write_endpoints: Publish the endpoints that change the repository.
        """
        object.__setattr__(self, "worktrees", worktrees)
        stacks: list[type[Any]] = []
        if endpoints or write_endpoints:
            from .endpoints import GitReads, GitWrites

            stacks = [
                stack
                for stack, published in ((GitReads, endpoints), (GitWrites, write_endpoints))
                if published
            ]
        super().__init__(
            "git", workspace=workspace, stacks=stacks, plugins=(RequiredProgram("git"),)
        )

    def client(self, root: Path, app: Any = None) -> GitClient:
        return GitClient(
            root, worktrees=self.worktrees, commands=Commands.for_application(app, root)
        )


__all__ = ["Git"]
