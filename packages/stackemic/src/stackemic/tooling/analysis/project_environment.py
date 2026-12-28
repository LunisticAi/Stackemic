"""Find a project's installed Stackemic application and its own Python environment.

Editors analyze a project from outside it: the language server runs in a private
environment that does not contain the project's dependencies. Loading the app graph
therefore needs the application export and the project's own interpreter.
"""

from __future__ import annotations

import sys
from pathlib import Path

from stackemic.runtime.application_service.file_exports import (
    APPLICATION_EXPORT_NAME,
    APPLICATION_EXPORT_VALUE,
    APPLICATION_MODULE_NAME,
    application_package,
)

from .import_identity import tomllib

APPLICATION_ENTRY_POINT_GROUP = "stackemic.apps"
VIRTUAL_ENVIRONMENT = ".venv"


def discover_application_export(project_root: Path) -> tuple[str, str] | None:
    """Return ``(module, symbol)`` of the application the project installs.

    A project installs its application with a ``stackemic.apps`` entry point. In the
    src layout its value names the module ``<package>.app:api``, and the application
    root is ``src/<package>/``. In the flat layout the value is the file-exports
    loader, which reads ``api`` from ``app.py`` in the project root.
    """
    pyproject = project_root / "pyproject.toml"
    try:
        with pyproject.open("rb") as handle:
            payload = tomllib.load(handle)
    except (OSError, tomllib.TOMLDecodeError):
        return None
    project = payload.get("project")
    entry_points = project.get("entry-points") if isinstance(project, dict) else None
    group = (
        entry_points.get(APPLICATION_ENTRY_POINT_GROUP) if isinstance(entry_points, dict) else None
    )
    if not isinstance(group, dict):
        return None
    for value in group.values():
        package = application_package(str(value))
        if package is not None:
            if not (project_root / "src" / package / f"{APPLICATION_MODULE_NAME}.py").is_file():
                return None
            return f"{package}.{APPLICATION_MODULE_NAME}", APPLICATION_EXPORT_NAME
    if APPLICATION_EXPORT_VALUE not in group.values():
        return None
    if not (project_root / f"{APPLICATION_MODULE_NAME}.py").is_file():
        return None
    return APPLICATION_MODULE_NAME, APPLICATION_EXPORT_NAME


def _environment_python(directory: Path) -> Path:
    relative = "Scripts/python.exe" if sys.platform == "win32" else "bin/python"
    return directory / VIRTUAL_ENVIRONMENT / relative


def project_python(project_root: Path) -> Path | None:
    """Return the interpreter of the project's ``.venv``.

    The search starts at the project root and walks up to the repository root, the
    first directory that contains ``.git``, so a workspace-level environment is found
    for a project in a subfolder.
    """
    directory = project_root.expanduser().absolute()
    while True:
        candidate = _environment_python(directory)
        if candidate.is_file():
            return candidate
        if (directory / ".git").exists() or directory.parent == directory:
            return None
        directory = directory.parent


__all__ = [
    "APPLICATION_ENTRY_POINT_GROUP",
    "discover_application_export",
    "project_python",
]
