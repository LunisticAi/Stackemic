"""Unit tests for verified SQLite backups."""

from __future__ import annotations

import contextlib
import sqlite3
from pathlib import Path

import pytest
from stackemic.databases.backups import (
    DatabaseBackupError,
    create_backup,
    default_backup_directory,
    discard_backup,
    list_backups,
    prune_backups,
    verify_backup,
)


def _make_plain_database(database: Path) -> None:
    with contextlib.closing(sqlite3.connect(database)) as connection:
        connection.execute("CREATE TABLE items (name TEXT)")
        connection.execute("INSERT INTO items (name) VALUES ('kept')")
        connection.commit()


def test_backup_copies_a_wal_database_and_verifies(tmp_path: Path) -> None:
    database = tmp_path / "app.sqlite3"
    writer = sqlite3.connect(database)
    reader = sqlite3.connect(database)
    try:
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute("CREATE TABLE items (name TEXT)")
        writer.execute("INSERT INTO items (name) VALUES ('kept')")
        writer.commit()

        backup = create_backup(database, default_backup_directory(database))
    finally:
        reader.close()
        writer.close()

    with contextlib.closing(sqlite3.connect(backup.path)) as copy:
        rows = copy.execute("SELECT name FROM items").fetchall()
    assert rows == [("kept",)]
    verify_backup(backup)


def test_tampered_backup_fails_verification(tmp_path: Path) -> None:
    database = tmp_path / "app.sqlite3"
    _make_plain_database(database)
    backup = create_backup(database, default_backup_directory(database))

    with backup.path.open("ab") as handle:
        handle.write(b"tampered")

    with pytest.raises(DatabaseBackupError) as error:
        verify_backup(backup)
    assert error.value.code == "backup_invalid"


def test_prune_keeps_the_newest(tmp_path: Path) -> None:
    database = tmp_path / "app.sqlite3"
    _make_plain_database(database)
    destination = default_backup_directory(database)
    first = create_backup(database, destination)
    second = create_backup(database, destination)
    third = create_backup(database, destination)

    deleted = prune_backups(destination, keep_newest=1)

    assert deleted == (first.path, second.path)
    assert list_backups(destination) == (third,)
    assert not first.path.exists()
    assert not second.path.exists()
    with pytest.raises(ValueError):
        prune_backups(destination, keep_newest=0)


def test_discard_removes_file_and_sidecar(tmp_path: Path) -> None:
    database = tmp_path / "app.sqlite3"
    _make_plain_database(database)
    backup = create_backup(database, default_backup_directory(database))
    sidecar = backup.path.with_name(backup.path.name + ".json")
    assert backup.path.exists()
    assert sidecar.exists()

    discard_backup(backup)

    assert not backup.path.exists()
    assert not sidecar.exists()


def test_missing_source_is_refused(tmp_path: Path) -> None:
    database = tmp_path / "absent.sqlite3"

    with pytest.raises(DatabaseBackupError) as error:
        create_backup(database, default_backup_directory(database))
    assert error.value.code == "backup_source_missing"
