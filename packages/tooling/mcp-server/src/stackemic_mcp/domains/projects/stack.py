"""Route-only Stackemic surface for project catalog operations."""

from __future__ import annotations

from collections.abc import Callable
from typing import cast

from stackemic import GET, BaseModel, Stack
from stackemic.errors import ValidationError

from .contracts import ProjectResult


def _validated(operation: Callable[[], object]) -> ProjectResult:
    try:
        return cast(ProjectResult, operation())
    except ValueError as exc:
        raise ValidationError(str(exc)) from exc


class Projects(Stack(BaseModel)):  # type: ignore[misc]
    """Read-only catalog of configured Stackemic projects."""

    __route__ = "projects"

    @GET("list")
    def list(
        self,
        page: int = 1,
        per_page: int = 50,
        query: str | None = None,
    ) -> ProjectResult:
        """List the Stackemic projects below the configured roots, with their ids."""

        return _validated(
            lambda: self.ctx.projects.list_projects(page=page, per_page=per_page, query=query)
        )

    @GET("get")
    def get(self, project_id: str) -> ProjectResult:
        """Read the name, the root folder, and the manifest of one project."""

        return _validated(lambda: self.ctx.projects.get_project(project_id))


__all__ = ["Projects"]
