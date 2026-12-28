"""Canonical route-path parameter parsing."""

from __future__ import annotations

import re

_PATH_PARAMETER_RE = re.compile(
    r"{(?P<name>[A-Za-z_][A-Za-z0-9_]*)(?::(?P<converter>[A-Za-z_][A-Za-z0-9_]*))?}"
)


def path_parameter_names(path: str | None) -> tuple[str, ...]:
    """Return parameter names without Starlette converter suffixes."""
    if not path:
        return ()
    return tuple(match.group("name") for match in _PATH_PARAMETER_RE.finditer(path))


def openapi_path_template(path: str | None) -> str:
    """Remove Starlette converters from an OpenAPI-compatible path template."""
    if not path:
        return ""
    return _PATH_PARAMETER_RE.sub(
        lambda match: f"{{{match.group('name')}}}",
        path,
    )


__all__ = ["openapi_path_template", "path_parameter_names"]
