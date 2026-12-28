"""The attestation of a quiescent WAL database leaves no WAL or shared-memory file behind."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from stackemic.runtime.services.schema_management.attestation import build_schema_attestation

from ._schema_instance import application_instance, upgrade_instance

pytestmark = [pytest.mark.integration, pytest.mark.migration_lifecycle]


def test_attestation_on_quiescent_wal_target_leaves_no_sidecars(tmp_path: Path) -> None:
    database = tmp_path / "app.sqlite3"
    instance = application_instance(tmp_path, database, revisions=True)
    upgrade_instance(instance)
    with closing(sqlite3.connect(database)) as connection:
        assert connection.execute("PRAGMA journal_mode=WAL").fetchone() == ("wal",)
    assert not Path(f"{database}-wal").exists()

    attestation = build_schema_attestation(instance)

    assert attestation["verified"] is True
    assert attestation["configured"] is True
    assert not Path(f"{database}-wal").exists()
    assert not Path(f"{database}-shm").exists()
