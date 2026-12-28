"""The readiness attestation reports the state of the version tables and only reads."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from sqlalchemy import create_engine, event
from stackemic.databases.migrations import database_engine
from stackemic.databases.schema_identity import opaque_database_identity
from stackemic.runtime.services.schema_management.attestation import (
    SchemaAttestationError,
    build_schema_attestation,
)

from ._schema_instance import application_instance, upgrade_instance

pytestmark = [pytest.mark.integration, pytest.mark.migration_lifecycle]


def test_application_without_revisions_is_unconfigured_and_verified(tmp_path: Path) -> None:
    database = tmp_path / "app.sqlite3"
    instance = application_instance(tmp_path, database)
    upgrade_instance(instance)

    attestation = build_schema_attestation(instance)

    assert attestation == {
        "configured": False,
        "database_identity": opaque_database_identity(backend="sqlite", target=database.resolve()),
        "revisions": ["hotswap_0001", "jobs_0002", "mesh_0006"],
        "verified": True,
    }


def test_upgraded_application_is_verified_with_identity(tmp_path: Path) -> None:
    database = tmp_path / "app.sqlite3"
    instance = application_instance(tmp_path, database, revisions=True)
    upgrade_instance(instance)

    attestation = build_schema_attestation(instance)

    assert attestation["configured"] is True
    assert attestation["verified"] is True
    assert "n0001" in attestation["revisions"]
    assert attestation["database_identity"] == opaque_database_identity(
        backend="sqlite", target=database.resolve()
    )


def test_pending_database_is_not_verified(tmp_path: Path) -> None:
    database = tmp_path / "app.sqlite3"
    instance = application_instance(tmp_path, database, revisions=True)
    with closing(sqlite3.connect(database)) as connection, connection:
        connection.execute("CREATE TABLE unrelated (id INTEGER)")
    before = database.read_bytes()

    attestation = build_schema_attestation(instance)

    assert attestation["configured"] is True
    assert attestation["verified"] is False
    assert attestation["revisions"] == []
    assert database.read_bytes() == before


@pytest.mark.parametrize("relative", ["app.sqlite3", "absent/app.sqlite3"])
def test_missing_database_is_not_verified_and_is_not_created(tmp_path: Path, relative: str) -> None:
    # Startup verification reports the missing file as database_missing; the attestation,
    # which the runtime service builds before startup, must not create it.
    database = tmp_path / relative
    instance = application_instance(tmp_path, database, revisions=True)

    attestation = build_schema_attestation(instance)

    assert attestation == {
        "configured": True,
        "database_identity": opaque_database_identity(backend="sqlite", target=database.resolve()),
        "revisions": [],
        "verified": False,
    }
    assert not database.exists()
    assert database.parent.exists() is (database.parent == tmp_path)


def test_attestation_does_not_run_the_connection_setup_of_the_application(
    tmp_path: Path,
) -> None:
    # The engine of the application sets the configured journal mode on each connection,
    # which writes to the file; the attestation must only read.
    database = tmp_path / "app.sqlite3"
    instance = application_instance(tmp_path, database, revisions=True)
    upgrade_instance(instance)
    instance.database_runtime.engine.dispose()
    application_engine = database_engine(database)
    event.listen(
        application_engine,
        "connect",
        lambda connection, _record: connection.execute("PRAGMA journal_mode=WAL"),
    )
    instance.database_runtime.engine = application_engine

    attestation = build_schema_attestation(instance)

    assert attestation["verified"] is True
    with closing(sqlite3.connect(database)) as connection:
        assert connection.execute("PRAGMA journal_mode").fetchone() == ("delete",)


def test_in_memory_database_has_no_identity(tmp_path: Path) -> None:
    instance = application_instance(tmp_path, tmp_path / "unused.sqlite3")
    instance.database_url = "sqlite://"
    instance.database_runtime.engine = create_engine("sqlite://")

    attestation = build_schema_attestation(instance)

    # Startup prepares an in-memory database in every mode, so it is verified before startup.
    assert attestation == {
        "configured": False,
        "database_identity": None,
        "revisions": [],
        "verified": True,
    }


def test_bootstrap_database_is_verified_before_startup_prepares_it(tmp_path: Path) -> None:
    from stackemic.runtime.services.schema_management import SchemaManagementConfig

    database = tmp_path / "app.sqlite3"
    instance = application_instance(
        tmp_path, database, schema_management=SchemaManagementConfig(mode="bootstrap")
    )

    attestation = build_schema_attestation(instance)

    assert attestation == {
        "configured": False,
        "database_identity": opaque_database_identity(backend="sqlite", target=database.resolve()),
        "revisions": [],
        "verified": True,
    }
    assert not database.exists() or database.stat().st_size == 0


def test_unreadable_database_raises(tmp_path: Path) -> None:
    database = tmp_path / "broken.sqlite3"
    database.write_bytes(b"this is not a database" * 100)
    instance = application_instance(tmp_path, database)

    with pytest.raises(SchemaAttestationError):
        build_schema_attestation(instance)


def test_invalid_revision_set_raises_an_attestation_error(tmp_path: Path) -> None:
    database = tmp_path / "app.sqlite3"
    instance = application_instance(tmp_path, database, revisions=True)
    upgrade_instance(instance)
    (tmp_path / "migrations" / "versions" / "broken.py").write_text(
        "revision = 'broken'\ndef upgrade(:\n", encoding="utf-8"
    )

    with pytest.raises(SchemaAttestationError, match="revisions"):
        build_schema_attestation(instance)
