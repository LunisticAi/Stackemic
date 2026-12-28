"""Endpoints that the Projects Orbit can publish."""

from __future__ import annotations

from typing import Any

from stackemic import GET, BaseModel, Stack

from .graph import Project, ProjectGraph


class ProjectReads(Stack(BaseModel)):  # type: ignore[misc]  # Stack() builds the base class
    """List the projects of the workspace."""

    __route__ = "projects"

    @GET("")
    async def projects(self) -> list[dict[str, Any]]:
        """List the projects. Paths are relative to the root project."""
        graph: ProjectGraph = await self.ctx.orbits.projects.graph()
        return [_project(graph, project) for project in graph.projects]

    @GET("owner")
    async def owner(self, path: str) -> dict[str, Any] | None:
        """Return the project that owns a path."""
        graph: ProjectGraph = await self.ctx.orbits.projects.graph()
        project = graph.project_for(path)
        return _project(graph, project) if project else None


def _project(graph: ProjectGraph, project: Project) -> dict[str, Any]:
    return {
        "id": project.id,
        "path": project.root.relative_to(graph.root).as_posix(),
        "enabled": project.enabled,
        "order": project.order,
        "tags": list(project.tags),
    }


__all__ = ["ProjectReads"]
