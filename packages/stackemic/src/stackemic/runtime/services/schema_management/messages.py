from __future__ import annotations

import sysconfig
from dataclasses import dataclass
from pathlib import Path

APPLICATION_ARGUMENT = "<module>:<attribute>"
UPGRADE_COMMAND = "alembic upgrade heads"
FENCED_UPGRADE_COMMAND = f"stackemic migrate upgrade --app {APPLICATION_ARGUMENT}"
INITIAL_REVISION_COMMAND = 'alembic revision --autogenerate -m "initial schema"'
REVISION_COMMAND = 'alembic revision --autogenerate -m "<change>"'
INIT_COMMAND = f"stackemic migrate init --app {APPLICATION_ARGUMENT}"


@dataclass(frozen=True)
class SchemaManagementRemediation:
    message: str
    commands: tuple[str, ...] = ()


def _in_installed_packages(project_root: Path | str) -> bool:
    """Whether `project_root` is in the installed packages of this Python environment."""

    root = Path(project_root).resolve()
    paths = sysconfig.get_paths()
    return any(
        root.is_relative_to(Path(paths[scheme_path]).resolve())
        for scheme_path in ("purelib", "platlib")
        if paths.get(scheme_path)
    )


def build_schema_management_remediation(
    *, project_root: Path | str | None
) -> SchemaManagementRemediation:
    """Name the command that brings a database to the revisions of the project."""

    if project_root is not None and _in_installed_packages(project_root):
        # An installed application is imported from its environment, not from a directory.
        instruction = (
            "Run with the Python environment of the installed application: "
            f"`{FENCED_UPGRADE_COMMAND}`, where `{APPLICATION_ARGUMENT}` is the import target "
            "of the application."
        )
    else:
        directory = str(project_root) if project_root is not None else "the project root"
        instruction = f"Run from {directory}: `{FENCED_UPGRADE_COMMAND}`."
    return SchemaManagementRemediation(
        commands=(FENCED_UPGRADE_COMMAND, UPGRADE_COMMAND),
        message=f"{instruction} It backs up the database and runs `{UPGRADE_COMMAND}`.",
    )


__all__ = [
    "APPLICATION_ARGUMENT",
    "FENCED_UPGRADE_COMMAND",
    "INIT_COMMAND",
    "INITIAL_REVISION_COMMAND",
    "REVISION_COMMAND",
    "SchemaManagementRemediation",
    "UPGRADE_COMMAND",
    "build_schema_management_remediation",
]
