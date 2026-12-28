"""A host upgrades, owns and attests the database of every preserve child that it mounts."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
from stackemic import GET, BaseModel, Stack, Stackemic
from stackemic.databases import SQLite
from stackemic.databases.backups import list_backups
from stackemic.databases.migrations import MigrationError
from stackemic.runtime.application_service import (
    ApplicationRuntimeClient,
    stop_application_runtime,
)
from stackemic.runtime.application_service.database_owner import DatabaseOwnership, database_owner
from stackemic.runtime.application_service.file_exports import APPLICATION_EXPORT_VALUE
from stackemic.runtime.internal.health import _check_schema_readiness
from stackemic.runtime.services.schema_management.attestation import (
    SchemaAttestationError,
    build_schema_attestation,
)
from stackemic.tooling.migrations.upgrade import (
    reset_development_database,
    upgrade_application_database,
)
from stackemic.tooling.testing import isolated_application_runtime
from starlette.testclient import TestClient

pytestmark = [pytest.mark.integration, pytest.mark.migration_lifecycle]

_REVISION = """import sqlalchemy as sa
from alembic import op

revision = {revision!r}
down_revision = {down!r}
branch_labels = depends_on = None


def upgrade():
    op.create_table({table!r}, sa.Column("id", sa.Integer, primary_key=True))
    {extra}


def downgrade():
    op.drop_table({table!r})
"""


class PreserveHostItem(Stack(BaseModel)):
    __tablename__ = "host_items"

    @GET("ping", auth=False)
    def ping(self) -> bool:
        return True


class PreserveMidItem(Stack(BaseModel)):
    __tablename__ = "mid_items"

    @GET("ping", auth=False)
    def ping(self) -> bool:
        return True


class PreserveLeafItem(Stack(BaseModel)):
    __tablename__ = "leaf_items"

    @GET("ping", auth=False)
    def ping(self) -> bool:
        return True


_STACKS = {"host": PreserveHostItem, "mid": PreserveMidItem, "leaf": PreserveLeafItem}


@pytest.fixture(autouse=True)
def _private_runtime_root(tmp_path: Path) -> Any:
    with isolated_application_runtime(tmp_path / "runtimes"):
        yield


def _write(
    root: Path, name: str, number: int, *, table: str | None = None, extra: str = "pass"
) -> None:
    versions = root / name / "migrations" / "versions"
    versions.mkdir(parents=True, exist_ok=True)
    revision = f"{name}{number:04d}"
    (versions / f"{revision}.py").write_text(
        _REVISION.format(
            revision=revision,
            down=f"{name}{number - 1:04d}" if number > 1 else None,
            table=table or (f"{name}_items" if number == 1 else f"{name}_extra_{number}"),
            extra=extra,
        ),
        encoding="utf-8",
    )


def _app(root: Path, name: str, *children: Stackemic, **options: Any) -> Stackemic:
    if not (root / name / "migrations").exists():
        _write(root, name, 1)
    values: dict[str, Any] = {
        "database": SQLite(str(root / f"{name}.db")),
        "mode": "prod",
        "project_root": root / name,
    }
    values.update(options)
    return Stackemic(
        name,
        stacks=[_STACKS[name]],
        apps=list(children),
        apps_modes={child.name: "preserve" for child in children},
        **values,
    )


def _heads(database: Path, prefix: str) -> list[str]:
    with closing(sqlite3.connect(database)) as connection:
        rows = connection.execute("SELECT version_num FROM alembic_version").fetchall()
    return sorted(row[0] for row in rows if row[0].startswith(prefix))


def _digest(database: Path) -> str:
    return hashlib.sha256(database.read_bytes()).hexdigest()


def _outcomes(receipt: dict[str, Any]) -> list[tuple[str, str]]:
    return [(entry["application"], entry["outcome"]) for entry in receipt["databases"]]


def test_one_host_upgrade_creates_every_database_and_the_host_starts(tmp_path: Path) -> None:
    host = _app(tmp_path, "host", _app(tmp_path, "mid"))

    receipt = upgrade_application_database(host)

    assert receipt["application"] == "host"
    assert receipt["database"] == str((tmp_path / "host.db").resolve())
    assert receipt["outcome"] == "applied"
    # A child comes before the application that mounts it.
    assert _outcomes(receipt) == [("mid", "applied"), ("host", "applied")]
    child = receipt["databases"][0]
    assert child["mount_path"] == "/apps/mid"
    assert child["database"] == str((tmp_path / "mid.db").resolve())
    assert child["backup"] is None
    assert child["before"]["recorded"] == []
    assert "mid0001" in child["after"]["recorded"]
    assert receipt["databases"][1]["mount_path"] is None
    with TestClient(host.app) as client:
        assert client.get("/apps/mid/mid_items/ping").status_code == 200


def test_a_pending_child_revision_makes_the_host_upgrade_applied(tmp_path: Path) -> None:
    host = _app(tmp_path, "host", _app(tmp_path, "mid"))
    upgrade_application_database(host)
    _write(tmp_path, "mid", 2)

    receipt = upgrade_application_database(host)

    assert (receipt["outcome"], receipt["changed"]) == ("applied", True)
    assert _outcomes(receipt) == [("mid", "applied"), ("host", "noop")]
    child, root = receipt["databases"]
    # Only the database that changes is copied.
    assert Path(child["backup"]["path"]).is_file()
    assert root["backup"] is None
    assert _heads(tmp_path / "mid.db", "mid") == ["mid0002"]


def test_a_child_inside_a_child_is_upgraded_and_attested(tmp_path: Path) -> None:
    host = _app(tmp_path, "host", _app(tmp_path, "mid", _app(tmp_path, "leaf")))

    receipt = upgrade_application_database(host)

    assert _outcomes(receipt) == [("leaf", "applied"), ("mid", "applied"), ("host", "applied")]
    assert receipt["databases"][0]["mount_path"] == "/apps/mid/apps/leaf"
    assert build_schema_attestation(host)["verified"] is True
    with TestClient(host.app) as client:
        assert client.get("/apps/mid/apps/leaf/leaf_items/ping").status_code == 200


def test_backups_of_every_application_have_their_own_folder(tmp_path: Path) -> None:
    leaf = _app(tmp_path, "leaf", database=SQLite(str(tmp_path / "a" / "state.db")))
    mid = _app(tmp_path, "mid", leaf, database=SQLite(str(tmp_path / "b" / "state.db")))
    host = _app(tmp_path, "host", mid, database=SQLite(str(tmp_path / "c" / "state.db")))
    upgrade_application_database(host)
    for name in ("leaf", "mid", "host"):
        _write(tmp_path, name, 2)

    receipt = upgrade_application_database(host, backup_directory=tmp_path / "backups")

    folders = [Path(entry["backup"]["path"]).parent for entry in receipt["databases"]]
    assert folders == [
        tmp_path / "backups" / "mid" / "leaf",
        tmp_path / "backups" / "mid",
        tmp_path / "backups",
    ]
    assert [len(list_backups(folder)) for folder in folders] == [1, 1, 1]


@pytest.mark.parametrize("owned", ["host", "mid", "leaf"])
def test_a_held_database_stops_the_upgrade_before_any_write(tmp_path: Path, owned: str) -> None:
    host = _app(tmp_path, "host", _app(tmp_path, "mid", _app(tmp_path, "leaf")))
    upgrade_application_database(host)
    for name in ("host", "mid", "leaf"):
        _write(tmp_path, name, 2)
    databases = [tmp_path / f"{name}.db" for name in ("host", "mid", "leaf")]
    before = [_digest(database) for database in databases]
    owner = DatabaseOwnership(
        tmp_path / f"{owned}.db", application="other", profile=None, runtime_home="/home/other"
    )
    owner.acquire()
    try:
        with pytest.raises(MigrationError) as raised:
            upgrade_application_database(host)
    finally:
        owner.release()

    assert raised.value.code == "migration_database_owned"
    assert raised.value.details["owner"]["application"] == "other"
    assert [_digest(database) for database in databases] == before
    assert not list(tmp_path.glob("*.backups"))
    # The refused upgrade keeps no lock.
    assert [database_owner(database) for database in databases] == [None, None, None]


def test_revisions_of_every_database_are_checked_before_any_write(tmp_path: Path) -> None:
    host = _app(tmp_path, "host", _app(tmp_path, "mid"))
    upgrade_application_database(host)
    _write(tmp_path, "mid", 2)
    with closing(sqlite3.connect(tmp_path / "host.db")) as connection, connection:
        connection.execute(
            "UPDATE alembic_version SET version_num='gone' WHERE version_num='host0001'"
        )
    before = _digest(tmp_path / "mid.db")

    with pytest.raises(MigrationError) as raised:
        upgrade_application_database(host)

    assert raised.value.code == "migration_alembic_failed"
    assert "Can't locate revision" in raised.value.message
    assert _digest(tmp_path / "mid.db") == before
    assert not list(tmp_path.glob("*.backups"))


def test_a_broken_child_revision_names_the_child_before_any_write(tmp_path: Path) -> None:
    host = _app(tmp_path, "host", _app(tmp_path, "mid"))
    (tmp_path / "mid" / "migrations" / "versions" / "broken.py").write_text(
        "revision = 'broken'\ndef upgrade(:\n", encoding="utf-8"
    )

    with pytest.raises(MigrationError, match="Application 'mid'"):
        upgrade_application_database(host)

    assert not (tmp_path / "mid.db").exists()
    assert not (tmp_path / "host.db").exists()


def test_a_failed_child_revision_reports_what_changed(tmp_path: Path) -> None:
    host = _app(tmp_path, "host", _app(tmp_path, "mid", _app(tmp_path, "leaf")))
    upgrade_application_database(host)
    _write(tmp_path, "leaf", 2)
    _write(tmp_path, "mid", 2, extra="op.execute('INSERT INTO absent VALUES (1)')")
    _write(tmp_path, "host", 2)
    before = {name: _digest(tmp_path / f"{name}.db") for name in ("mid", "host")}

    with pytest.raises(MigrationError) as raised:
        upgrade_application_database(host)

    error = raised.value
    assert error.code == "migration_alembic_failed"
    assert "Application 'mid'" in error.message
    receipt = error.details["receipt"]
    assert receipt["outcome"] == "failed"
    assert receipt["stop"]["outcome"] == "absent"
    assert _outcomes(receipt) == [("leaf", "applied"), ("mid", "failed"), ("host", "pending")]
    # Every database that needs a change was copied before the first write.
    assert all(Path(entry["backup"]["path"]).is_file() for entry in receipt["databases"])
    assert _heads(tmp_path / "leaf.db", "leaf") == ["leaf0002"]
    assert _heads(tmp_path / "mid.db", "mid") == ["mid0001"]
    assert {name: _digest(tmp_path / f"{name}.db") for name in ("mid", "host")} == before
    json.dumps(error.to_dict())


def test_an_unexpected_revision_error_also_reports_what_changed(tmp_path: Path) -> None:
    host = _app(tmp_path, "host", _app(tmp_path, "mid"))
    upgrade_application_database(host)
    _write(tmp_path, "mid", 2, extra="raise RuntimeError('private detail')")

    with pytest.raises(MigrationError) as raised:
        upgrade_application_database(host)

    assert raised.value.code == "migration_upgrade_failed"
    assert "RuntimeError" in raised.value.message
    assert "private detail" not in json.dumps(raised.value.to_dict())
    assert _outcomes(raised.value.details["receipt"]) == [("mid", "failed"), ("host", "noop")]


def test_children_that_prepare_themselves_are_reported_as_skipped(tmp_path: Path) -> None:
    development = {"mode": "dev", "schema_management": {"mode": "bootstrap"}}
    leaf = _app(tmp_path, "leaf", database=SQLite(":memory:"), **development)
    mid = _app(tmp_path, "mid", leaf, **development)
    host = _app(tmp_path, "host", mid)

    receipt = upgrade_application_database(host)

    assert _outcomes(receipt) == [("leaf", "skipped"), ("mid", "skipped"), ("host", "applied")]
    in_memory, bootstrap, _root = receipt["databases"]
    assert (in_memory["reason"], in_memory["database"]) == ("in_memory", None)
    assert bootstrap["reason"] == "bootstrap"
    assert bootstrap["database"] == str((tmp_path / "mid.db").resolve())
    assert not (tmp_path / "mid.db").exists()
    assert build_schema_attestation(host)["verified"] is True


def test_reset_leaves_the_children_and_names_them(tmp_path: Path) -> None:
    mid = _app(tmp_path, "mid")
    host = _app(tmp_path, "host", mid, mode="dev", schema_management={"mode": "bootstrap"})
    upgrade_application_database(host)
    before = _digest(tmp_path / "mid.db")

    receipt = reset_development_database(host)

    assert receipt["preserved"] == [
        {
            "application": "mid",
            "database": str((tmp_path / "mid.db").resolve()),
            "mount_path": "/apps/mid",
        }
    ]
    assert _digest(tmp_path / "mid.db") == before


def test_the_attestation_names_the_application_that_is_behind(tmp_path: Path) -> None:
    host = _app(tmp_path, "host", _app(tmp_path, "mid"))

    missing = build_schema_attestation(host)
    upgrade_application_database(host)
    current = build_schema_attestation(host)
    _write(tmp_path, "mid", 2)
    behind = build_schema_attestation(host)

    def verified(attestation: dict[str, Any]) -> dict[str, bool]:
        return {item["application"]: item["verified"] for item in attestation["applications"]}

    assert (missing["verified"], verified(missing)) == (False, {"mid": False, "host": False})
    assert (current["verified"], verified(current)) == (True, {"mid": True, "host": True})
    assert (behind["verified"], verified(behind)) == (False, {"mid": False, "host": True})
    # The fields of the host itself stay at the top level.
    assert behind["revisions"] == current["revisions"]
    assert behind["database_identity"] == behind["applications"][1]["database_identity"]


def test_an_unreadable_child_database_names_the_child(tmp_path: Path) -> None:
    host = _app(tmp_path, "host", _app(tmp_path, "mid"))
    upgrade_application_database(host)
    (tmp_path / "mid.db").write_bytes(b"this is not a database" * 100)

    with pytest.raises(SchemaAttestationError, match="Application 'mid'"):
        build_schema_attestation(host)


def test_a_host_without_children_has_no_application_list(tmp_path: Path) -> None:
    host = _app(tmp_path, "host")
    receipt = upgrade_application_database(host)

    assert _outcomes(receipt) == [("host", "applied")]
    assert set(build_schema_attestation(host)) == {
        "configured",
        "database_identity",
        "revisions",
        "verified",
    }


def test_readiness_fails_while_a_child_is_behind(tmp_path: Path) -> None:
    host = _app(tmp_path, "host", _app(tmp_path, "mid"))
    upgrade_application_database(host)
    with TestClient(host.app):
        assert _check_schema_readiness(host) == (True, "ok")
        _write(tmp_path, "mid", 2)
        assert _check_schema_readiness(host) == (False, "schema_not_ready")


_APP_SOURCE = """
import os
from pathlib import Path

from stackemic import BaseModel, Stack, Stackemic
from stackemic.databases import SQLite

ROOT = Path(os.environ["STACKEMIC_TEST_PROJECT_ROOT"])


class HostNote(BaseModel):
    __tablename__ = "preserve_host_notes"


class HostNotes(Stack(HostNote)):
    pass


class ChildNote(BaseModel):
    __tablename__ = "preserve_mid_notes"


class ChildNotes(Stack(ChildNote)):
    pass


def create_app():
    child = Stackemic(
        "mid", stacks=[ChildNotes], database=SQLite(str(ROOT / "mid.db")),
        mode="prod", project_root=ROOT / "mid",
    )
    return Stackemic(
        os.environ["STACKEMIC_TEST_APP_NAME"], stacks=[HostNotes], apps=[child],
        apps_modes={"mid": "preserve"}, database=SQLite(str(ROOT / "host.db")),
        mode="prod", project_root=ROOT / "host",
    )


def __getattr__(name):
    if name != "api":
        raise AttributeError(f"module has no attribute {name!r}")
    global api
    try:
        return api
    except NameError:
        api = create_app()
        return api
"""


def _install(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[str, Any]:
    project_root = tmp_path / "project"
    for name in ("host", "mid"):
        _write(project_root, name, 1, table=f"preserve_{name}_notes")
    app_name = "preserve-host-" + hashlib.sha256(str(tmp_path).encode("utf-8")).hexdigest()[:12]
    source_root = tmp_path / "source"
    source_root.mkdir()
    (source_root / "app.py").write_text(_APP_SOURCE.lstrip(), encoding="utf-8")
    dist_info = tmp_path / "stackemic_preserve_host_fixture-1.0.dist-info"
    dist_info.mkdir()
    (dist_info / "METADATA").write_text(
        "Metadata-Version: 2.1\nName: stackemic-preserve-host-fixture\nVersion: 1.0\n",
        encoding="utf-8",
    )
    (dist_info / "entry_points.txt").write_text(
        f"[stackemic.apps]\n{app_name} = {APPLICATION_EXPORT_VALUE}\n", encoding="utf-8"
    )
    (dist_info / "direct_url.json").write_text(
        json.dumps({"dir_info": {"editable": True}, "url": source_root.as_uri()}),
        encoding="utf-8",
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    pythonpath = os.environ.get("PYTHONPATH", "")
    monkeypatch.setenv(
        "PYTHONPATH", os.pathsep.join(part for part in (str(tmp_path), pythonpath) if part)
    )
    monkeypatch.setenv("STACKEMIC_TEST_APP_NAME", app_name)
    monkeypatch.setenv("STACKEMIC_TEST_PROJECT_ROOT", str(project_root))
    spec = importlib.util.spec_from_file_location("preserve_host_fixture", source_root / "app.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return app_name, module.create_app()


def test_a_running_host_owns_the_child_database(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app_name, host = _install(tmp_path, monkeypatch)
    project_root = tmp_path / "project"
    child_database = project_root / "mid.db"
    upgrade_application_database(host)
    client = ApplicationRuntimeClient(
        app_name=app_name, workspace=tmp_path, startup_timeout_seconds=60.0
    )
    try:
        ready = client.ensure_running()
        owner = database_owner(child_database)
        assert owner is not None
        assert (owner["application"], owner["role"]) == (app_name, "runtime")
        assert [item["application"] for item in ready["schema_attestation"]["applications"]] == [
            "mid",
            app_name,
        ]

        _write(project_root, "mid", 2)
        before = _digest(child_database)
        with pytest.raises(MigrationError) as raised:
            upgrade_application_database(host.apps.mid.source)
        assert raised.value.code == "migration_database_owned"
        assert app_name in raised.value.message
        assert _digest(child_database) == before

        # The host upgrade stops the host runtime once, then upgrades the child.
        receipt = upgrade_application_database(host, lock_timeout=10.0)
        assert receipt["stop"]["outcome"] == "stopped"
        assert _outcomes(receipt) == [("mid", "applied"), (app_name, "noop")]
        assert database_owner(child_database) is None
        assert client.ensure_running()["schema_attestation"]["verified"] is True
    finally:
        stop_application_runtime(app_name, timeout_seconds=30.0, client=client)
    assert database_owner(child_database) is None
    assert database_owner(project_root / "host.db") is None
