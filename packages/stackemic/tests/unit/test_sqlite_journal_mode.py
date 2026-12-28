from __future__ import annotations

import sqlite3
import subprocess
import sys
from contextlib import ExitStack, closing
from pathlib import Path

import pytest
from sqlalchemy.exc import OperationalError
from stackemic.databases import SQLite
from stackemic.databases.sqlite import SQLiteJournalModeError


def _journal_mode(connection) -> str:
    return str(connection.exec_driver_sql("PRAGMA journal_mode").scalar_one()).lower()


def _header_mode(path: Path) -> bytes:
    return path.read_bytes()[18:20]


def test_journal_mode_defaults_to_delete(tmp_path: Path) -> None:
    assert SQLite(str(tmp_path / "app.db")).journal_mode == "delete"


@pytest.mark.parametrize("value", ["truncate", "WAL", "persist", "memory", "off", ""])
def test_journal_mode_rejects_unknown_value(tmp_path: Path, value: str) -> None:
    with pytest.raises(ValueError, match="journal_mode must be 'delete' or 'wal'"):
        SQLite(str(tmp_path / "app.db"), journal_mode=value)  # type: ignore[arg-type]


@pytest.mark.parametrize("value", [None, 1, True, b"wal"])
def test_journal_mode_rejects_non_string(tmp_path: Path, value: object) -> None:
    with pytest.raises(TypeError, match="journal_mode must be 'delete' or 'wal'"):
        SQLite(str(tmp_path / "app.db"), journal_mode=value)  # type: ignore[arg-type]


@pytest.mark.parametrize("path", [None, ":memory:"])
def test_wal_rejects_in_memory_database(path: str | None) -> None:
    with pytest.raises(ValueError, match="journal_mode='wal' requires file-backed SQLite"):
        SQLite(path, journal_mode="wal")


def test_in_memory_database_keeps_memory_journal() -> None:
    adapter = SQLite()
    runtime = adapter.build()

    with runtime.engine.connect() as connection:
        assert _journal_mode(connection) == "memory"
    readiness = adapter.check_readiness()
    assert readiness.ready is True
    assert "journal_mode=memory" in readiness.details


def test_wal_is_applied_to_every_pool_connection(tmp_path: Path) -> None:
    database = tmp_path / "app.db"
    adapter = SQLite(str(database), journal_mode="wal", pool_size=2, max_overflow=1)
    runtime = adapter.build()

    with ExitStack() as stack:
        connections = [stack.enter_context(runtime.engine.connect()) for _ in range(3)]
        assert len({id(item.connection.dbapi_connection) for item in connections}) == 3
        assert [_journal_mode(item) for item in connections] == ["wal", "wal", "wal"]
    adapter.close()

    assert _header_mode(database) == b"\x02\x02"


def test_delete_mode_converts_a_wal_file_on_first_connection(tmp_path: Path) -> None:
    database = tmp_path / "app.db"
    with closing(sqlite3.connect(database)) as connection:
        assert connection.execute("PRAGMA journal_mode=WAL").fetchone() == ("wal",)
        connection.execute("CREATE TABLE items (id INTEGER PRIMARY KEY)")
        connection.commit()
    adapter = SQLite(str(database))
    runtime = adapter.build()

    with runtime.engine.connect() as connection:
        assert _journal_mode(connection) == "delete"
    adapter.close()

    assert _header_mode(database) == b"\x01\x01"


def test_journal_mode_change_fails_while_another_process_holds_wal(tmp_path: Path) -> None:
    database = tmp_path / "app.db"
    with closing(sqlite3.connect(database)) as connection:
        assert connection.execute("PRAGMA journal_mode=WAL").fetchone() == ("wal",)
        connection.execute("CREATE TABLE items (id INTEGER PRIMARY KEY)")
        connection.commit()
    holder = subprocess.Popen(
        [
            sys.executable,
            "-c",
            (
                "import sqlite3, sys\n"
                "connection = sqlite3.connect(sys.argv[1])\n"
                "connection.execute('SELECT COUNT(*) FROM items').fetchone()\n"
                "print('ready', flush=True)\n"
                "sys.stdin.readline()\n"
            ),
            str(database),
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert holder.stdout is not None
        assert holder.stdout.readline().strip() == "ready"
        adapter = SQLite(str(database), busy_timeout_seconds=0.1)
        runtime = adapter.build()

        with pytest.raises(OperationalError):
            runtime.engine.connect()
        assert adapter.check_readiness().ready is False
    finally:
        assert holder.stdin is not None
        holder.stdin.write("\n")
        holder.stdin.flush()
        holder.wait(timeout=10)


def test_journal_mode_mismatch_raises_typed_error() -> None:
    adapter = SQLite(
        db_url="sqlite:///file:stackemic_journal_mismatch?mode=memory&cache=shared&uri=true",
        journal_mode="wal",
    )
    runtime = adapter.build()

    with pytest.raises(SQLiteJournalModeError, match="expected 'wal'"):
        runtime.engine.connect()


def test_closing_the_adapter_removes_wal_sidecars(tmp_path: Path) -> None:
    database = tmp_path / "app.db"
    adapter = SQLite(str(database), journal_mode="wal")
    runtime = adapter.build()
    with runtime.engine.begin() as connection:
        connection.exec_driver_sql("CREATE TABLE items (id INTEGER PRIMARY KEY)")
        connection.exec_driver_sql("INSERT INTO items DEFAULT VALUES")
    assert Path(f"{database}-wal").exists()

    adapter.close()

    assert not Path(f"{database}-wal").exists()
    assert not Path(f"{database}-shm").exists()
    with closing(sqlite3.connect(f"{database.as_uri()}?mode=ro&immutable=1", uri=True)) as reader:
        assert reader.execute("SELECT COUNT(*) FROM items").fetchone() == (1,)


def test_readiness_reports_wal_journal_mode(tmp_path: Path) -> None:
    adapter = SQLite(str(tmp_path / "app.db"), journal_mode="wal")

    readiness = adapter.check_readiness()

    assert readiness.ready is True
    assert "foreign-key enforcement enabled" in readiness.details
    assert "journal_mode=wal" in readiness.details
