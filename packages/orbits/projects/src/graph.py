"""The projects of one workspace and the paths that each one owns."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from stackemic.orbits import PathScope

from .errors import ProjectConfigurationError, ProjectNotFoundError


@dataclass(frozen=True)
class Project:
    id: str
    root: Path
    marker: Path | None = None
    """The file or folder that marks the project. ``None`` when a declared project has none."""
    enabled: bool = True
    order: int | None = None
    tags: tuple[str, ...] = ()
    metadata: Mapping[str, object] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "root", Path(self.root).expanduser().resolve())


@dataclass(frozen=True)
class ProjectGraph:
    """The root project and the projects in its folder.

    A disabled project does not count: its files belong to the project around it.
    """

    root: Path
    projects: tuple[Project, ...]

    def __post_init__(self) -> None:
        object.__setattr__(self, "root", Path(self.root).expanduser().resolve())
        workspace = PathScope(self.root)
        ids: set[str] = set()
        roots: set[Path] = set()
        for project in self.projects:
            if not workspace.contains(project.root):
                raise ProjectConfigurationError(
                    f"Project {project.id!r} is outside the root project: {project.root}"
                )
            if project.id in ids:
                raise ProjectConfigurationError(f"Two projects have the id {project.id!r}")
            if project.root in roots:
                raise ProjectConfigurationError(f"Two projects have the folder {project.root}")
            ids.add(project.id)
            roots.add(project.root)

    @property
    def enabled(self) -> tuple[Project, ...]:
        return tuple(project for project in self.projects if project.enabled)

    def project(self, project_id: str) -> Project:
        """Return the project with this id, enabled or not."""
        for project in self.projects:
            if project.id == project_id:
                return project
        raise ProjectNotFoundError(f"No project has the id {project_id!r}")

    def project_for(self, path: str | Path) -> Project | None:
        """Return the enabled project that owns ``path``: the nearest one around it."""
        absolute = self.root / Path(path).expanduser()
        owners = [item for item in self.enabled if PathScope(item.root).contains(absolute)]
        return max(owners, key=lambda item: len(item.root.parts), default=None)

    def nested(self, project_id: str) -> tuple[Project, ...]:
        """Return the enabled projects inside the folder of a project."""
        parent = self.project(project_id)
        around = PathScope(parent.root)
        return tuple(
            item for item in self.enabled if item.id != parent.id and around.contains(item.root)
        )

    def scope(
        self, project_id: str, *, include_nested: bool = False, paths: Sequence[str | Path] = ()
    ) -> PathScope:
        """Return the paths of a project, for ``git.within`` or ``files.within``.

        Args:
            project_id: The project.
            include_nested: Also cover the projects in its folder.
            paths: Cover only these paths of the project.
        """
        project = self.project(project_id)
        nested = () if include_nested else self.nested(project_id)
        return PathScope(
            project.root,
            included=tuple(Path(path) for path in paths),
            excluded=tuple(item.root for item in nested),
        )


__all__ = ["Project", "ProjectGraph"]
