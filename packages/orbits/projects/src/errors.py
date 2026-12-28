"""Errors of the Projects Orbit."""

from __future__ import annotations

from stackemic.errors import StackemicError


class ProjectNotFoundError(StackemicError):
    """No folder has the marker, or no project has the id."""

    status = 404
    code = "project_not_found"


class ProjectConfigurationError(StackemicError):
    """Two projects share an id or a folder, or a project is outside the root project."""

    status = 500
    code = "project_configuration_invalid"


__all__ = ["ProjectConfigurationError", "ProjectNotFoundError"]
