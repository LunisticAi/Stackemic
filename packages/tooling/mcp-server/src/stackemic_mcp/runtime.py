"""Runtime context assembly for the developer MCP application."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from .integrations import ProjectCatalogService, RuntimeControlService


@dataclass(frozen=True)
class RuntimeContext:
    project_root: Path
    values: dict[str, object]


def build_runtime_context(
    project_root: Path | str,
    *,
    project_roots: tuple[Path | str, ...] = (),
    enable_runtime_control: bool = False,
) -> RuntimeContext:
    projects = ProjectCatalogService(project_root, project_roots)
    runtime = RuntimeControlService(
        enable_control=enable_runtime_control,
        project_root=projects.primary_root,
        list_workspace_apps=projects.application_entry_points,
    )
    return RuntimeContext(
        project_root=projects.primary_root,
        values={"projects": projects, "runtime": runtime},
    )


__all__ = ["RuntimeContext", "build_runtime_context"]
