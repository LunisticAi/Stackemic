"""The `stackemic migrate` commands: parser, text and JSON output, and the real CLI on a project."""

from __future__ import annotations

import argparse
import json
import os
import shlex
import subprocess
import sys
import textwrap
from argparse import Namespace
from pathlib import Path

import pytest
from stackemic.databases.migrations import MigrationError
from stackemic.runtime.application_service.paths import runtime_home, service_lock_file
from stackemic.runtime.application_service.service import ServiceLock
from stackemic.runtime.services.schema_management.messages import (
    build_schema_management_remediation,
)
from stackemic.tooling.cli import main
from stackemic.tooling.dispatch import dispatch
from stackemic.tooling.parser import build_parser

ROOT = Path(__file__).resolve().parents[4]
APPLICATION_NAME = "cli-migrate-app"

APP_SOURCE = textwrap.dedent(
    """\
    import os
    from pathlib import Path

    from sqlalchemy import Integer
    from stackemic import BaseModel, SchemaManagementConfig, Stack, Stackemic
    from stackemic.databases import SQLite
    from stackemic.schema import Mapped, String, mapped_column

    attributes = {
        "__tablename__": "cli_notes",
        "__annotations__": {"title": Mapped[str]},
        "title": mapped_column(String(100), nullable=False),
    }
    if os.environ.get("CLI_EXTRA_COLUMN") == "1":
        attributes["__annotations__"]["priority"] = Mapped[int | None]
        attributes["priority"] = mapped_column(Integer, nullable=True)
    CliNote = type("CliNote", (BaseModel,), attributes)
    CliNoteStack = type("CliNoteStack", (Stack(CliNote),), {})

    app = Stackemic(
        "cli-migrate-app",
        stacks=[CliNoteStack],
        database=SQLite(os.environ["CLI_DATABASE"]),
        mode="prod",
        schema_management=SchemaManagementConfig(mode="verify"),
        project_root=Path(__file__).resolve().parent,
    )
    """
)


def _migrate_subparsers() -> dict[str, argparse.ArgumentParser]:
    parser = build_parser()
    top = next(a for a in parser._actions if isinstance(a, argparse._SubParsersAction))
    migrate = top.choices["migrate"]
    inner = next(a for a in migrate._actions if isinstance(a, argparse._SubParsersAction))
    return dict(inner.choices)


def test_migrate_has_only_init_upgrade_and_reset() -> None:
    assert set(_migrate_subparsers()) == {"init", "upgrade", "reset"}


@pytest.mark.parametrize(
    "removed",
    ["status", "revision", "check", "stamp", "plan", "ensure", "verify", "downgrade", "history"],
)
def test_migrate_parser_rejects_removed_operations(removed: str) -> None:
    with pytest.raises(SystemExit) as raised:
        build_parser().parse_args(["migrate", removed])
    assert raised.value.code == 2


def test_migrate_parser_binds_the_application_and_options() -> None:
    parser = build_parser()
    assert parser.parse_args(["migrate", "upgrade"]).app == "app:app"
    upgrade = parser.parse_args(
        [
            "migrate",
            "upgrade",
            "--app",
            "shop.main:api",
            "--lock-timeout",
            "2.5",
            "--stop-timeout",
            "45",
            "--backup-directory",
            "/var/backups",
            "--json",
        ]
    )
    assert (
        upgrade.app,
        upgrade.lock_timeout,
        upgrade.stop_timeout,
        upgrade.backup_directory,
        upgrade.json,
    ) == ("shop.main:api", 2.5, 45.0, Path("/var/backups"), True)
    assert parser.parse_args(["migrate", "upgrade"]).stop_timeout == 30.0
    reset = parser.parse_args(["migrate", "reset", "--yes"])
    assert (reset.app, reset.yes, reset.json, reset.stop_timeout) == ("app:app", True, False, 30.0)
    with pytest.raises(SystemExit):
        parser.parse_args(["migrate", "init"])
    assert parser.parse_args(["migrate", "init", "--app", "a:b"]).app == "a:b"


@pytest.mark.parametrize("value", ["nan", "inf", "-1"])
def test_migrate_upgrade_rejects_unsafe_lock_timeout(value: str) -> None:
    with pytest.raises(SystemExit):
        build_parser().parse_args(["migrate", "upgrade", "--lock-timeout", value])


@pytest.mark.parametrize("operation", ["upgrade", "reset"])
@pytest.mark.parametrize("value", ["nan", "inf", "-1", "0"])
def test_migrate_rejects_a_stop_timeout_that_is_not_positive(operation: str, value: str) -> None:
    with pytest.raises(SystemExit):
        build_parser().parse_args(["migrate", operation, "--stop-timeout", value])


def test_remediation_commands_are_the_fenced_upgrade_and_the_alembic_command() -> None:
    remediation = build_schema_management_remediation(project_root="/srv/app")
    fenced, plain = remediation.commands
    words = shlex.split(fenced)
    args = build_parser().parse_args(words[1:])
    assert (words[0], args.command, args.migrate_cmd) == ("stackemic", "migrate", "upgrade")
    assert args.app == "<module>:<attribute>"
    assert plain == "alembic upgrade heads"
    assert "/srv/app" in remediation.message


def test_dispatch_routes_migrate_to_handler(monkeypatch: pytest.MonkeyPatch) -> None:
    called = {"value": False}

    def _fake_handle_migrate(_args: Namespace) -> int:
        called["value"] = True
        return 7

    import stackemic.tooling.commands.migrate as migrate_module

    monkeypatch.setattr(migrate_module, "handle_migrate", _fake_handle_migrate)

    result = dispatch(Namespace(command="migrate", migrate_cmd="upgrade", app="app:app"))

    assert called["value"] is True
    assert result == 7


def test_migrate_cli_converts_unexpected_failures_to_structured_json(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import stackemic.tooling.commands.migrate as migrate_module

    def _broken(_app: str) -> object:
        raise RuntimeError("secret internal details")

    monkeypatch.setattr(migrate_module, "load_stackemic_instance", _broken)

    result = migrate_module.handle_migrate(
        Namespace(migrate_cmd="upgrade", app="app:app", json=True)
    )
    output = capsys.readouterr().out
    payload = json.loads(output)

    assert result == 2
    assert payload == {
        "code": "migration_internal_error",
        "message": "RuntimeError",
        "operation": "upgrade",
        "outcome": "failed",
    }
    assert "secret internal details" not in output


def test_migrate_upgrade_text_reports_the_stopped_runtime(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import stackemic.tooling.commands.migrate as migrate_module

    calls: list[dict[str, object]] = []

    def _upgrade(_instance: object, **kwargs: object) -> dict[str, object]:
        calls.append(kwargs)
        return {
            "application": "shop",
            "databases": [
                {
                    "after": {"recorded": ["n0001"]},
                    "application": "shop",
                    "backup": {"path": "/var/backups/shop.sqlite3"},
                    "database": "/srv/shop.sqlite3",
                    "mount_path": None,
                    "outcome": "applied",
                }
            ],
            "stop": {"outcome": "stopped", "status": "stopped"},
        }

    monkeypatch.setattr(migrate_module, "load_stackemic_instance", lambda _app: object())
    monkeypatch.setattr(migrate_module, "upgrade_application_database", _upgrade)

    result = migrate_module.handle_migrate(
        Namespace(
            migrate_cmd="upgrade",
            app="app:app",
            json=False,
            lock_timeout=0.0,
            stop_timeout=12.0,
            backup_directory=None,
        )
    )

    assert result == 0
    assert calls == [{"backup_directory": None, "lock_timeout": 0.0, "stop_timeout": 12.0}]
    assert capsys.readouterr().out.splitlines() == [
        "Running: alembic upgrade heads",
        "Stopped runtime shop; the next client call starts it again",
        "Backup: /var/backups/shop.sqlite3",
        "Database: /srv/shop.sqlite3 at n0001",
    ]


@pytest.mark.parametrize("as_json", [False, True])
def test_migrate_upgrade_says_that_a_disabled_app_stays_stopped(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], as_json: bool
) -> None:
    import stackemic.tooling.commands.migrate as migrate_module
    from stackemic.runtime.application_service import disable_application_runtime

    receipt = {
        "application": "shop",
        "databases": [],
        "stop": {"outcome": "stopped", "status": "stopped"},
    }
    monkeypatch.setattr(migrate_module, "load_stackemic_instance", lambda _app: object())
    monkeypatch.setattr(
        migrate_module, "upgrade_application_database", lambda _instance, **_kwargs: receipt
    )
    disable_application_runtime("shop", timeout_seconds=5.0, reason="memory bug")

    arguments = Namespace(
        migrate_cmd="upgrade",
        app="app:app",
        json=as_json,
        lock_timeout=0.0,
        stop_timeout=12.0,
        backup_directory=None,
    )
    assert migrate_module.handle_migrate(arguments) == 0

    output = capsys.readouterr().out
    if as_json:
        assert json.loads(output)["disabled"]["reason"] == "memory bug"
    else:
        assert output.splitlines()[1:] == [
            "Runtime shop is disabled and stays stopped. "
            "To enable it, run: stackemic runtime enable shop"
        ]


def test_migrate_upgrade_text_prints_the_statements_that_moved_old_version_tables(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import stackemic.tooling.commands.migrate as migrate_module

    def _upgrade(_instance: object, **_kwargs: object) -> dict[str, object]:
        entry = {
            "after": {"recorded": ["a0001", "jobs_0001"]},
            "application": "shop",
            "backup": {"path": "/var/backups/shop.sqlite3"},
            "database": "/srv/shop.sqlite3",
            "mount_path": None,
            "outcome": "applied",
            "moved": {
                "removed": ["mesh_0001"],
                "retired": ["core_0001"],
                "revisions": ["jobs_0001"],
                "statements": [
                    "DELETE FROM alembic_version WHERE version_num = 'mesh_0001'",
                    "INSERT INTO alembic_version (version_num) VALUES ('jobs_0001')",
                    "DROP TABLE _stackemic_framework_version",
                ],
                "tables": ["_stackemic_framework_version"],
            },
        }
        return {
            "application": "shop",
            "databases": [entry],
            "stop": {"outcome": "absent", "status": "stopped"},
        }

    monkeypatch.setattr(migrate_module, "load_stackemic_instance", lambda _app: object())
    monkeypatch.setattr(migrate_module, "upgrade_application_database", _upgrade)

    result = migrate_module.handle_migrate(
        Namespace(
            migrate_cmd="upgrade",
            app="app:app",
            json=False,
            lock_timeout=0.0,
            stop_timeout=30.0,
            backup_directory=None,
        )
    )

    assert result == 0
    assert capsys.readouterr().out.splitlines() == [
        "Running: alembic upgrade heads",
        "Backup: /var/backups/shop.sqlite3",
        "Moved the old version tables _stackemic_framework_version into alembic_version:",
        "  DELETE FROM alembic_version WHERE version_num = 'mesh_0001'",
        "  INSERT INTO alembic_version (version_num) VALUES ('jobs_0001')",
        "  DROP TABLE _stackemic_framework_version",
        "Removed from alembic_version: mesh_0001",
        "Dropped retired revisions: core_0001",
        "Database: /srv/shop.sqlite3 at a0001, jobs_0001",
    ]


def _upgrade_arguments() -> Namespace:
    return Namespace(
        migrate_cmd="upgrade",
        app="app:app",
        json=False,
        lock_timeout=0.0,
        stop_timeout=30.0,
        backup_directory=None,
    )


def test_migrate_upgrade_text_reports_every_application_of_the_host(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import stackemic.tooling.commands.migrate as migrate_module

    receipt = {
        "application": "shop",
        "databases": [
            {
                "application": "cache",
                "backup": None,
                "database": None,
                "mount_path": "/apps/cache",
                "outcome": "skipped",
                "reason": "in_memory",
            },
            {
                "after": {"recorded": ["b0002"]},
                "application": "billing",
                "backup": {"path": "/var/backups/billing/billing.sqlite3"},
                "database": "/srv/billing.sqlite3",
                "mount_path": "/apps/billing",
                "outcome": "applied",
            },
            {
                "after": {"recorded": ["n0001"]},
                "application": "shop",
                "backup": None,
                "database": "/srv/shop.sqlite3",
                "mount_path": None,
                "outcome": "noop",
            },
        ],
        "stop": {"outcome": "absent", "status": "stopped"},
    }
    monkeypatch.setattr(migrate_module, "load_stackemic_instance", lambda _app: object())
    monkeypatch.setattr(
        migrate_module, "upgrade_application_database", lambda _instance, **_kwargs: receipt
    )

    assert migrate_module.handle_migrate(_upgrade_arguments()) == 0
    assert capsys.readouterr().out.splitlines() == [
        "Running: alembic upgrade heads",
        "Application cache (/apps/cache): skipped, its database is in memory",
        "Application billing (/apps/billing): applied",
        "Backup: /var/backups/billing/billing.sqlite3",
        "Database: /srv/billing.sqlite3 at b0002",
        "Application shop: noop",
        "Backup: none (no pending revision)",
        "Database: /srv/shop.sqlite3 at n0001",
    ]


def test_migrate_upgrade_text_reports_a_partial_failure(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import stackemic.tooling.commands.migrate as migrate_module

    backup = {"path": "/var/backups/billing.sqlite3"}
    receipt = {
        "databases": [
            {
                "application": "billing",
                "backup": backup,
                "database": "/srv/billing.sqlite3",
                "mount_path": "/apps/billing",
                "outcome": "applied",
            },
            {
                "application": "shop",
                "backup": None,
                "database": "/srv/shop.sqlite3",
                "mount_path": None,
                "outcome": "failed",
            },
        ]
    }

    def _failed(_instance: object, **_kwargs: object) -> object:
        raise MigrationError("migration_alembic_failed", "No.", details={"receipt": receipt})

    monkeypatch.setattr(migrate_module, "load_stackemic_instance", lambda _app: object())
    monkeypatch.setattr(migrate_module, "upgrade_application_database", _failed)

    assert migrate_module.handle_migrate(_upgrade_arguments()) == 2
    assert capsys.readouterr().err.splitlines() == [
        "error[migration_alembic_failed]: No.",
        "  billing (/apps/billing): applied, /srv/billing.sqlite3, backup /var/backups/billing.sqlite3",
        "  shop: failed, /srv/shop.sqlite3, no backup",
    ]


def test_migrate_reset_text_names_the_children_that_it_leaves(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import stackemic.tooling.commands.migrate as migrate_module

    receipt = {
        "after": {"recorded": ["n0001"]},
        "application": "shop",
        "database": "/srv/shop.sqlite3",
        "deleted": ["/srv/shop.sqlite3"],
        "preserved": [
            {
                "application": "billing",
                "database": "/srv/billing.sqlite3",
                "mount_path": "/apps/billing",
            }
        ],
        "stop": None,
    }
    monkeypatch.setattr(migrate_module, "load_stackemic_instance", lambda _app: object())
    monkeypatch.setattr(
        migrate_module,
        "migration_target",
        lambda _instance: Namespace(database="/srv/shop.sqlite3"),
    )
    monkeypatch.setattr(
        migrate_module, "reset_development_database", lambda _instance, **_kwargs: receipt
    )
    arguments = Namespace(
        migrate_cmd="reset", app="app:app", json=False, yes=True, lock_timeout=0.0, stop_timeout=1.0
    )

    assert migrate_module.handle_migrate(arguments) == 0
    assert capsys.readouterr().out.splitlines() == [
        "Deleted /srv/shop.sqlite3",
        "Running: alembic upgrade heads",
        "Database: /srv/shop.sqlite3 at n0001",
        "Not reset: application billing (/apps/billing), /srv/billing.sqlite3",
    ]


def test_migrate_failure_prints_the_code_and_message_on_stderr(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import stackemic.tooling.commands.migrate as migrate_module

    def _refused(_app: str) -> object:
        raise MigrationError("migration_runtime_active", "The runtime is running.")

    monkeypatch.setattr(migrate_module, "load_stackemic_instance", _refused)

    result = migrate_module.handle_migrate(
        Namespace(migrate_cmd="upgrade", app="app:app", json=False)
    )
    captured = capsys.readouterr()

    assert result == 2
    assert captured.out == ""
    assert captured.err == "error[migration_runtime_active]: The runtime is running.\n"


def test_migrate_cli_prints_migration_errors_as_failure_objects_with_json(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import stackemic.tooling.commands.migrate as migrate_module

    def _refused(_app: str) -> object:
        raise MigrationError("migration_database_not_file", "No file.", details={"a": 1})

    monkeypatch.setattr(migrate_module, "load_stackemic_instance", _refused)

    result = migrate_module.handle_migrate(
        Namespace(migrate_cmd="upgrade", app="app:app", json=True)
    )

    assert result == 2
    assert json.loads(capsys.readouterr().out) == {
        "code": "migration_database_not_file",
        "details": {"a": 1},
        "message": "No file.",
        "operation": "upgrade",
        "outcome": "failed",
    }


def test_migrate_cli_prints_a_failed_backup_as_a_failure_object(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import stackemic.tooling.commands.migrate as migrate_module
    from stackemic.databases.backups import DatabaseBackupError

    def _failed(_app: str) -> object:
        raise DatabaseBackupError("backup_integrity_failed", "The copy is damaged.")

    monkeypatch.setattr(migrate_module, "load_stackemic_instance", _failed)

    result = migrate_module.handle_migrate(
        Namespace(migrate_cmd="upgrade", app="app:app", json=True)
    )

    assert result == 2
    assert json.loads(capsys.readouterr().out) == {
        "code": "backup_integrity_failed",
        "details": {},
        "message": "The copy is damaged.",
        "operation": "upgrade",
        "outcome": "failed",
    }


def test_migrate_main_emits_structured_json_for_argument_errors(
    capsys: pytest.CaptureFixture[str],
) -> None:
    result = main(["migrate", "revision"])
    captured = capsys.readouterr()

    assert result == 2
    assert captured.err == ""
    assert json.loads(captured.out) == {
        "code": "migration_arguments_invalid",
        "details": {},
        "message": "Migration arguments are invalid.",
        "operation": "revision",
        "outcome": "failed",
    }


def test_migrate_subprocess_argument_errors_are_machine_readable() -> None:
    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "stackemic.tooling.cli",
            "migrate",
            "upgrade",
            "--lock-timeout",
            "nan",
        ],
        capture_output=True,
        check=False,
        text=True,
    )
    payload = json.loads(completed.stdout)

    assert completed.returncode == 2
    assert completed.stderr == ""
    assert payload["code"] == "migration_arguments_invalid"
    assert payload["operation"] == "upgrade"


def test_parser_uses_canonical_stackemic_program_name() -> None:
    assert build_parser().format_help().startswith("usage: stackemic ")


@pytest.fixture
def project(tmp_path: Path) -> Path:
    directory = tmp_path / "project"
    directory.mkdir()
    (directory / "app.py").write_text(APP_SOURCE, encoding="utf-8")
    return directory


def _environment(project: Path, extra_env: dict[str, str] | None = None) -> dict[str, str]:
    return {
        **os.environ,
        "CLI_DATABASE": str(project / "data.sqlite3"),
        "PYTHONPATH": os.pathsep.join([str(ROOT), str(project)]),
        **(extra_env or {}),
    }


def _run(
    project: Path, module: list[str], *args: str, extra_env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", *module, *args],
        cwd=project,
        env=_environment(project, extra_env),
        capture_output=True,
        text=True,
        check=False,
    )


def _cli(project: Path, *args: str, extra_env: dict[str, str] | None = None):  # type: ignore[no-untyped-def]
    return _run(
        project,
        ["stackemic.tooling.cli", "migrate"],
        *args,
        "--app",
        "app:app",
        extra_env=extra_env,
    )


def _alembic(project: Path, *args: str, extra_env: dict[str, str] | None = None):  # type: ignore[no-untyped-def]
    return _run(project, ["alembic"], *args, extra_env=extra_env)


def _revise(project: Path, message: str, extra_env: dict[str, str] | None = None) -> None:
    """alembic upgrade heads and alembic revision --autogenerate on a scratch database."""

    scratch = {**(extra_env or {}), "CLI_DATABASE": str(project / "scratch.sqlite3")}
    assert _alembic(project, "upgrade", "heads", extra_env=scratch).returncode == 0
    completed = _alembic(project, "revision", "--autogenerate", "-m", message, extra_env=scratch)
    assert completed.returncode == 0, completed.stderr


def _init_and_revise(project: Path) -> None:
    assert _cli(project, "init").returncode == 0
    _revise(project, "initial schema")


def test_migrate_init_writes_the_alembic_files_and_prints_the_next_command(project: Path) -> None:
    completed = _cli(project, "init")

    assert completed.returncode == 0, completed.stderr
    for name in ("alembic.ini", "migrations/env.py", "migrations/script.py.mako"):
        assert (project / name).is_file()
        assert f"Wrote {(project / name).resolve()}" in completed.stdout
    assert "First: alembic upgrade heads" in completed.stdout
    assert 'Next: alembic revision --autogenerate -m "initial schema"' in completed.stdout
    assert "Then: alembic upgrade heads" in completed.stdout
    again = _cli(project, "init")
    assert again.returncode == 2
    assert "error[migration_project_exists]" in again.stderr


def test_migrate_upgrade_prints_the_alembic_command_and_the_backup(project: Path) -> None:
    _init_and_revise(project)
    first = _cli(project, "upgrade")
    assert first.returncode == 0, first.stderr
    assert "Running: alembic upgrade heads" in first.stdout
    assert "Backup: none (new database)" in first.stdout

    extra = {"CLI_EXTRA_COLUMN": "1"}
    _revise(project, "add priority", extra)
    second = _cli(project, "upgrade", extra_env=extra)

    assert second.returncode == 0, second.stderr
    assert "Running: alembic upgrade heads" in second.stdout
    assert "Backup: " in second.stdout and "Backup: none" not in second.stdout
    assert "Database: " in second.stdout


def test_migrate_upgrade_json_prints_the_receipt(project: Path) -> None:
    _init_and_revise(project)

    completed = _cli(project, "upgrade", "--json")

    assert completed.returncode == 0, completed.stderr
    receipt = json.loads(completed.stdout)
    assert receipt["outcome"] == "applied"
    assert receipt["application"] == APPLICATION_NAME
    assert receipt["stop"]["outcome"] == "absent"
    assert receipt["after"]["current"] is True
    assert {"hotswap_0001", "jobs_0002", "mesh_0006"} <= set(receipt["after"]["recorded"])
    again = json.loads(_cli(project, "upgrade", "--json").stdout)
    assert again["outcome"] == "noop"


def test_migrate_upgrade_refuses_active_runtime(project: Path) -> None:
    _init_and_revise(project)
    lock = ServiceLock(service_lock_file(runtime_home(APPLICATION_NAME)))
    assert lock.acquire()
    try:
        completed = _cli(project, "upgrade")
        as_json = _cli(project, "upgrade", "--json")
    finally:
        lock.release()

    assert completed.returncode == 2
    assert "error[migration_runtime_active]" in completed.stderr
    assert json.loads(as_json.stdout)["code"] == "migration_runtime_active"
    assert not (project / "data.sqlite3").exists()


def test_migrate_upgrade_of_a_project_without_revisions_creates_only_the_framework_tables(
    project: Path,
) -> None:
    assert _cli(project, "init").returncode == 0

    completed = _cli(project, "upgrade", "--json")

    assert completed.returncode == 0, completed.stderr
    assert json.loads(completed.stdout)["after"]["current"] is True


def test_migrate_reset_needs_yes(project: Path) -> None:
    (project / "data.sqlite3").write_bytes(b"")

    completed = _cli(project, "reset")

    assert completed.returncode == 2
    assert "Add --yes to delete" in completed.stderr
    assert (project / "data.sqlite3").exists()


def test_migrate_reset_prints_the_deleted_files(project: Path) -> None:
    source = APP_SOURCE.replace('mode="prod"', 'mode="dev"').replace(
        'SchemaManagementConfig(mode="verify")', 'SchemaManagementConfig(mode="bootstrap")'
    )
    (project / "app.py").write_text(source, encoding="utf-8")
    database = project / "data.sqlite3"
    database.write_bytes(b"")

    completed = _cli(project, "reset", "--yes")

    assert completed.returncode == 0, completed.stderr
    assert f"Deleted {database.resolve()}" in completed.stdout
    assert "Running: alembic upgrade heads" in completed.stdout
    assert database.stat().st_size > 0
