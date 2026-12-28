from __future__ import annotations

import sysconfig
from pathlib import Path
from types import SimpleNamespace

import pytest
from stackemic.runtime.services.schema_management import context as context_module
from stackemic.runtime.services.schema_management.context import (
    resolve_schema_context,
)
from stackemic.runtime.services.schema_management.messages import (
    FENCED_UPGRADE_COMMAND,
    UPGRADE_COMMAND,
    build_schema_management_remediation,
)


def test_schema_context_contains_exact_application_identity(tmp_path: Path) -> None:
    database = tmp_path / "data/app.sqlite3"
    instance = SimpleNamespace(
        database_url=f"sqlite:///{database}",
        name="users.api",
        project_key="users-api",
        project_root=tmp_path,
    )

    context = resolve_schema_context(instance)

    assert context.application == "users.api"
    assert context.project_key == "users-api"
    assert context.project_root == tmp_path
    assert context.db_url == f"sqlite:///{database}"


def test_schema_context_never_uses_cache_as_migration_authority(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        context_module,
        "_latest_runtime_record_for_key",
        lambda _project_key: {
            "app_name": "cached.api",
            "artifacts_etag": "cached-etag",
            "db_url": f"sqlite:///{tmp_path / 'cached.sqlite3'}",
            "project_root": str(tmp_path / "cached-project"),
        },
    )
    monkeypatch.setattr(
        context_module,
        "_artifacts_etag_from_cache",
        lambda _project_key: "artifact-cache-etag",
    )

    context = resolve_schema_context(
        SimpleNamespace(
            database_url=None,
            name=None,
            project_key="users-api",
            project_root=None,
            session_factory=None,
        )
    )

    assert context.application is None
    assert context.project_root is None
    assert context.db_url is None
    assert context.artifacts_etag == "cached-etag"


def test_remediation_names_the_upgrade_command(tmp_path: Path) -> None:
    remediation = build_schema_management_remediation(project_root=tmp_path)

    assert remediation.commands == (FENCED_UPGRADE_COMMAND, UPGRADE_COMMAND)
    assert remediation.commands == (
        "stackemic migrate upgrade --app <module>:<attribute>",
        "alembic upgrade heads",
    )
    assert remediation.message == (
        f"Run from {tmp_path}: `{FENCED_UPGRADE_COMMAND}`. "
        f"It backs up the database and runs `{UPGRADE_COMMAND}`."
    )


@pytest.mark.parametrize("scheme_path", ["purelib", "platlib"])
def test_remediation_of_an_installed_application_names_no_run_directory(scheme_path: str) -> None:
    # An application installed as a wheel has its project root in the installed packages; the
    # operator runs the command with the Python environment of the application, from anywhere.
    project_root = Path(sysconfig.get_paths()[scheme_path]) / "installed_app"

    remediation = build_schema_management_remediation(project_root=project_root)

    assert remediation.commands == (FENCED_UPGRADE_COMMAND, UPGRADE_COMMAND)
    assert remediation.message == (
        "Run with the Python environment of the installed application: "
        f"`{FENCED_UPGRADE_COMMAND}`, where `<module>:<attribute>` is the import target of "
        f"the application. It backs up the database and runs `{UPGRADE_COMMAND}`."
    )
    assert str(project_root) not in remediation.message


def test_remediation_falls_back_to_project_root_wording_without_root() -> None:
    remediation = build_schema_management_remediation(project_root=None)

    assert remediation.message.startswith(f"Run from the project root: `{FENCED_UPGRADE_COMMAND}`.")
