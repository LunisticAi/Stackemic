"""The Files Orbit."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from stackemic.orbits import WorkspaceOrbit, WorkspaceSource
from stackemic.orbits.commands import Commands

from .client import FileClient


class Files(WorkspaceOrbit):
    """Gives endpoints ``self.ctx.orbits.files``."""

    client_type = FileClient

    def __init__(
        self, workspace: WorkspaceSource | None = None, *, endpoints: bool = False
    ) -> None:
        """Create the Orbit.

        Args:
            workspace: A folder, or a function that gets the request and returns a folder. The
                default is the ``project_root`` of the application.
            endpoints: Publish the endpoints that list files and folders.
        """
        stacks: list[type[Any]] = []
        if endpoints:
            from .endpoints import FileReads

            stacks = [FileReads]
        super().__init__("files", workspace=workspace, stacks=stacks)

    def client(self, root: Path, app: Any = None) -> FileClient:
        return FileClient(root, commands=Commands.for_application(app, root))


__all__ = ["Files"]
