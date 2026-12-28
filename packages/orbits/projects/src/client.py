"""Clients that find the projects of one workspace."""

from __future__ import annotations

import os
from collections.abc import Collection, Iterable
from pathlib import Path

from stackemic.orbits import OrbitClient, WorkspaceRoot, threaded

from .errors import ProjectNotFoundError
from .graph import Project, ProjectGraph
from .markers import Marker
from .specs import ProjectSpec

GIT = Marker(".git")
"""The default marker. It is a folder in a clone and a file in a worktree."""


class SyncProjectClient:
    """Finds the projects of one workspace. ``ProjectClient`` is its async form."""

    def __init__(
        self,
        workspace: str | Path,
        *,
        marker: Marker = GIT,
        projects: Iterable[ProjectSpec] = (),
        discover: bool = True,
        root_id: str = "root",
        skip: Collection[str] = ("node_modules",),
    ) -> None:
        """Create the client.

        Args:
            workspace: The folder where the search starts.
            marker: The path that marks the root of a project.
            projects: Projects that the application declares.
            discover: Also find the projects that have the marker and are not declared.
            root_id: The id of the root project.
            skip: Names of folders that the search does not enter. It never enters a folder
                that starts with a dot.
        """
        self.workspace = WorkspaceRoot(Path(workspace))
        self.marker = marker
        self.projects = tuple(projects)
        self.discover = discover
        self.root_id = root_id
        self.skip = frozenset(skip)

    def root(self) -> Path | None:
        """Return the nearest folder with the marker: the workspace or a folder above it."""
        folder = self.workspace.path
        return next((path for path in (folder, *folder.parents) if self.marker.find(path)), None)

    def nested_roots(self) -> tuple[Path, ...]:
        """Return the folders below the workspace that have the marker.

        The search does not enter a folder that it found.
        """
        return self._nested_roots(self.workspace.path)

    def graph(
        self, *, projects: Iterable[ProjectSpec] | None = None, discover: bool | None = None
    ) -> ProjectGraph:
        """Return the root project, the declared projects, and the ones that were found.

        A value that is given replaces the option of the client for this call.
        """
        root = self.root()
        if root is None:
            raise ProjectNotFoundError(
                f"No folder with {self.marker.path} was found at the workspace or above it"
            )
        specs = self.projects if projects is None else projects
        found = [Project(self.root_id, root, self.marker.find(root), order=0)]
        found += [self._declared(root, spec) for spec in specs]
        if self.discover if discover is None else discover:
            known = {project.root for project in found}
            found += [
                Project(folder.relative_to(root).as_posix(), folder, self.marker.find(folder))
                for folder in self._nested_roots(root)
                if folder not in known
            ]
        found.sort(key=lambda item: (item.order is None, item.order or 0, item.id))
        return ProjectGraph(root, tuple(found))

    def _declared(self, root: Path, spec: ProjectSpec) -> Project:
        folder = (root / spec.path).resolve()
        return Project(
            id=spec.id or Path(os.path.relpath(folder, root)).as_posix(),
            root=folder,
            marker=self.marker.find(folder),
            enabled=spec.enabled,
            order=spec.order,
            tags=spec.tags,
            metadata=spec.metadata,
        )

    def _nested_roots(self, start: Path) -> tuple[Path, ...]:
        found: list[Path] = []
        for current, folders, _files in os.walk(start):
            folder = Path(current)
            if folder != start and self.marker.find(folder):
                found.append(folder)
                folders.clear()
                continue
            folders[:] = [
                name for name in folders if not name.startswith(".") and name not in self.skip
            ]
        return tuple(sorted(found))


class ProjectClient(OrbitClient[SyncProjectClient]):
    """Finds the projects of one workspace.

    ``sync`` is the same client for synchronous code.
    """

    def __init__(
        self,
        workspace: str | Path,
        *,
        marker: Marker = GIT,
        projects: Iterable[ProjectSpec] = (),
        discover: bool = True,
        root_id: str = "root",
        skip: Collection[str] = ("node_modules",),
    ) -> None:
        super().__init__(
            SyncProjectClient(
                workspace,
                marker=marker,
                projects=projects,
                discover=discover,
                root_id=root_id,
                skip=skip,
            )
        )

    root = threaded(SyncProjectClient.root)
    nested_roots = threaded(SyncProjectClient.nested_roots)
    graph = threaded(SyncProjectClient.graph)


__all__ = ["GIT", "ProjectClient", "SyncProjectClient"]
