from __future__ import annotations

from pathlib import Path
from typing import Any, Iterable

from stackemic.databases import SchemaInspection
from stackemic.databases.migrations import MigrationError, MigrationStatus

from .constants import SCHEMA_CODE_NOT_READY, SCHEMA_CODE_REVISIONS_MISSING
from .context import SchemaContext
from .log_rendering import render_schema_management_server_log
from .messages import (
    FENCED_UPGRADE_COMMAND,
    INIT_COMMAND,
    INITIAL_REVISION_COMMAND,
    UPGRADE_COMMAND,
    SchemaManagementRemediation,
    build_schema_management_remediation,
)


class SchemaValidationError(RuntimeError):
    """Structured startup failure raised when schema policy blocks the runtime."""

    def __init__(
        self,
        message: str,
        *,
        code: str,
        inspection: SchemaInspection,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.inspection = inspection


def migration_not_current(
    status: MigrationStatus,
    *,
    project_root: Path | str | None,
    old_tables: tuple[str, ...] = (),
) -> SchemaValidationError:
    """Return the verify-mode failure for a database whose version tables are not at head."""

    remediation = build_schema_management_remediation(project_root=project_root)
    lines = [
        "The database is not at the revisions of this application.",
        f"- recorded {list(status.recorded)}, heads {list(status.heads)}"
        + (f", unknown {list(status.unknown)}" if status.unknown else ""),
    ]
    if status.unknown:
        # An upgrade refuses revisions it does not contain, so it cannot be the remedy here.
        lines.append(
            "The database records revisions that this release does not contain: a newer "
            "release upgraded it. Deploy that release again, or restore the backup taken "
            "before its upgrade."
        )
        commands: tuple[str, ...] = ()
    elif old_tables:
        # Plain alembic does not read the old tables; only the fenced upgrade moves them.
        lines.append(
            f"The database still records revisions in {', '.join(old_tables)}. "
            f"`{FENCED_UPGRADE_COMMAND}` moves those rows into alembic_version and drops "
            "those tables."
        )
        lines.append(remediation.message)
        commands = (FENCED_UPGRADE_COMMAND,)
    else:
        lines.append(remediation.message)
        commands = tuple(remediation.commands)
    lines.append("")
    lines.append(
        render_schema_management_server_log(
            route="schema.startup",
            status="blocked",
            reason=SCHEMA_CODE_NOT_READY,
            project_key=None,
            db_url=None,
            commands=commands,
        )
    )
    return SchemaValidationError(
        "\n".join(lines), code=SCHEMA_CODE_NOT_READY, inspection=SchemaInspection()
    )


def revisions_missing(
    *, versions_directory: Path | str, project_root: Path | str | None, mode: str
) -> SchemaValidationError:
    """Return the verify startup failure for a revision history that has no revisions."""

    location = str(project_root) if project_root is not None else "the project root"
    init_line = (
        [f"The project has no alembic.ini. Write the Alembic files first: `{INIT_COMMAND}`."]
        if project_root is None or not (Path(project_root) / "alembic.ini").is_file()
        else []
    )
    lines = [
        f"No application revisions in {versions_directory}. "
        "Verify startup and `stackemic migrate upgrade` need revisions; a bootstrap start builds "
        "the tables of an application without revisions from its models.",
        *init_line,
        f"Run from {location}: `{INITIAL_REVISION_COMMAND}`. Read the generated file and commit it.",
        "Then start the application again."
        if mode == "bootstrap"
        else f"Then run `{UPGRADE_COMMAND}` and start the application again.",
        "",
        render_schema_management_server_log(
            route="schema.startup",
            status="blocked",
            reason=SCHEMA_CODE_REVISIONS_MISSING,
            project_key=None,
            db_url=None,
            commands=(INITIAL_REVISION_COMMAND, UPGRADE_COMMAND),
        ),
    ]
    return SchemaValidationError(
        "\n".join(lines), code=SCHEMA_CODE_REVISIONS_MISSING, inspection=SchemaInspection()
    )


def migration_failure_message(error: MigrationError) -> str:
    """The message of a failed Alembic step, followed by the routed log block."""

    return f"{error.message}\n\n" + render_schema_management_server_log(
        route="schema.startup",
        status="blocked",
        reason=error.code,
        project_key=None,
        db_url=None,
        commands=(),
    )


def render_schema_runtime_error(
    *,
    models: Iterable[Any],
    context: SchemaContext,
    code: str,
    inspection: SchemaInspection,
    details: str | None = None,
    remediation: SchemaManagementRemediation | None = None,
) -> str:
    model_names = (
        ", ".join(
            str(getattr(model, "__name__", None) or getattr(model, "name", None) or model)
            for model in models
        )
        or "none"
    )
    issue = inspection.database_issue
    database_location = (
        issue.location
        if issue is not None
        else context.db_url or inspection.database_location or "<unknown>"
    )
    if remediation is None:
        remediation = build_schema_management_remediation(project_root=context.project_root)
    difference_lines: list[str] = []
    if issue is not None:
        difference_lines.insert(0, f"Database issue: {issue.details}")
    if details and not difference_lines:
        difference_lines.append(f"Details: {details}")
    routed_log = render_schema_management_server_log(
        route="schema.startup",
        status="blocked",
        reason=code,
        project_key=context.project_key,
        db_url=database_location,
        commands=remediation.commands,
        details=details,
    )
    return (
        f"Database schema validation failed for stacks [{model_names}].\n"
        f"Database: {database_location}\n"
        f"Reason: {code}\n"
        f"{chr(10).join(difference_lines)}\n"
        f"{remediation.message}\n\n"
        f"{routed_log}"
    )


__all__ = [
    "SchemaValidationError",
    "migration_failure_message",
    "migration_not_current",
    "render_schema_runtime_error",
    "revisions_missing",
]
