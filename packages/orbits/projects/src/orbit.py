"""The Projects Orbit."""

from __future__ import annotations

from collections.abc import Collection, Iterable
from pathlib import Path
from typing import Any

from stackemic.orbits import WorkspaceOrbit, WorkspaceSource

from .client import GIT, ProjectClient
from .markers import Marker
from .specs import ProjectSpec


class Projects(WorkspaceOrbit):
    """Gives endpoints ``self.ctx.orbits.projects``."""

    client_type = ProjectClient
    options: dict[str, Any]

    def __init__(
        self,
        workspace: WorkspaceSource | None = None,
        *,
        marker: Marker = GIT,
        projects: Iterable[ProjectSpec] = (),
        discover: bool = True,
        root_id: str = "root",
        skip: Collection[str] = ("node_modules",),
        endpoints: bool = False,
    ) -> None:
        """Create the Orbit.

        Args:
            workspace: A folder, or a function that gets the request and returns a folder. The
                default is the ``project_root`` of the application.
            marker: The path that marks the root of a project. The default is ``.git``.
            projects: Projects that the application declares.
            discover: Also find the projects that have the marker and are not declared.
            root_id: The id of the root project.
            skip: Names of folders that the search does not enter.
            endpoints: Publish the endpoints that list the projects.
        """
        object.__setattr__(
            self,
            "options",
            {
                "marker": marker,
                "projects": tuple(projects),
                "discover": discover,
                "root_id": root_id,
                "skip": tuple(skip),
            },
        )
        stacks: list[type[Any]] = []
        if endpoints:
            from .endpoints import ProjectReads

            stacks = [ProjectReads]
        super().__init__("projects", workspace=workspace, stacks=stacks)

    def client(self, root: Path, app: Any = None) -> ProjectClient:
        return ProjectClient(root, **self.options)


__all__ = ["Projects"]
