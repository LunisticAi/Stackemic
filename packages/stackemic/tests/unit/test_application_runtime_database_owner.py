from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest
from stackemic.runtime.application_service import paths as runtime_paths
from stackemic.runtime.application_service.database_owner import (
    DATABASE_OWNED_CODE,
    DatabaseOwnedError,
    DatabaseOwnership,
    database_owner,
    own_databases,
)
from stackemic.runtime.services.schema_management.target import sqlite_database_file

_HOME = "/home/me/.cache/stackemic/application-runtimes/shop-0123456789abcdef"


def _ownership(database: Path, *, profile: str | None = None) -> DatabaseOwnership:
    return DatabaseOwnership(database, application="shop", profile=profile, runtime_home=_HOME)


def _owner(database: Path, *, profile: str | None = None) -> dict[str, object]:
    return {
        "application": "shop",
        "database": str(database.resolve()),
        "pid": os.getpid(),
        "profile": profile,
        "role": "runtime",
        "runtime_home": _HOME,
    }


def test_the_lock_is_keyed_by_the_real_path_of_the_database(tmp_path: Path) -> None:
    project = tmp_path / "project"
    (project / "data").mkdir(parents=True)
    database = project / "data" / "state.db"
    database.touch()
    link = tmp_path / "link.db"
    link.symlink_to(database)

    relative = sqlite_database_file("sqlite:///data/state.db", project)
    linked = sqlite_database_file(f"sqlite:///{link}", project)

    assert relative == linked == database.resolve()
    assert runtime_paths.database_owner_lock_file(link) == runtime_paths.database_owner_lock_file(
        database
    )
    assert runtime_paths.database_owner_lock_file(
        tmp_path / "other.db"
    ) != runtime_paths.database_owner_lock_file(database)


def test_the_lock_sits_in_a_private_folder_outside_every_runtime_home(tmp_path: Path) -> None:
    database = tmp_path / "state.db"
    ownership = _ownership(database)
    ownership.acquire()
    try:
        lock = runtime_paths.database_owner_lock_file(database)
        assert lock.parent.name == "database-owners"
        assert lock.parent.parent == runtime_paths.profile_runtime_home("shop", None).parent.parent
        assert stat.S_IMODE(lock.parent.stat().st_mode) == 0o700
        assert stat.S_IMODE(lock.stat().st_mode) == 0o600
        assert not database.exists()
    finally:
        ownership.release()


def test_a_second_runtime_is_refused_and_names_the_owner(tmp_path: Path) -> None:
    database = tmp_path / "state.db"
    first = _ownership(database)
    second = _ownership(database, profile="dev-shop-0123456789")
    first.acquire()
    try:
        with pytest.raises(DatabaseOwnedError) as raised:
            second.acquire()
    finally:
        first.release()

    error = raised.value
    assert error.code == DATABASE_OWNED_CODE == "database_owned_by_other_runtime"
    assert error.owner == _owner(database)
    message = str(error)
    assert str(database.resolve()) in message
    assert f"pid {os.getpid()}" in message
    assert "the default profile" in message
    assert _HOME in message

    second.acquire()
    second.release()


def test_the_owner_is_read_only_while_a_runtime_holds_the_lock(tmp_path: Path) -> None:
    database = tmp_path / "state.db"
    assert database_owner(database) is None

    ownership = _ownership(database, profile="alice")
    ownership.acquire()
    try:
        assert database_owner(database) == _owner(database, profile="alice")
    finally:
        ownership.release()

    # The released lock file still holds the last owner; it no longer owns the database.
    assert runtime_paths.database_owner_lock_file(database).exists()
    assert database_owner(database) is None


def test_release_is_idempotent_and_acquire_twice_is_refused(tmp_path: Path) -> None:
    ownership = _ownership(tmp_path / "state.db")
    ownership.acquire()
    try:
        with pytest.raises(RuntimeError):
            ownership.acquire()
    finally:
        ownership.release()
    ownership.release()


def test_own_databases_takes_every_lock_and_releases_them_together(tmp_path: Path) -> None:
    databases = [tmp_path / "child.db", tmp_path / "host.db"]
    held = own_databases(databases, application="shop", profile=None, runtime_home=_HOME)
    try:
        assert [database_owner(database) for database in databases] == [
            _owner(database) for database in databases
        ]
    finally:
        held.close()
    assert [database_owner(database) for database in databases] == [None, None]


def test_own_databases_keeps_no_lock_when_one_database_is_owned(tmp_path: Path) -> None:
    first, second = tmp_path / "child.db", tmp_path / "host.db"
    other = _ownership(second, profile="alice")
    other.acquire()
    try:
        with pytest.raises(DatabaseOwnedError) as raised:
            own_databases([first, second], application="shop", profile=None, runtime_home=_HOME)
        assert database_owner(first) is None
    finally:
        other.release()
    assert raised.value.database == second.resolve()


_HOLDER = """
import sys
from pathlib import Path

from stackemic.runtime.application_service.database_owner import DatabaseOwnership

ownership = DatabaseOwnership(
    Path(sys.argv[1]), application="shop", profile=None, runtime_home="/home"
)
ownership.acquire()
print("held", flush=True)
sys.stdin.read()
"""


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX process kill")
def test_a_killed_owner_releases_the_database(tmp_path: Path) -> None:
    database = tmp_path / "state.db"
    environment = os.environ.copy()
    environment["PYTHONPATH"] = os.pathsep.join(sys.path)
    holder = subprocess.Popen(
        [sys.executable, "-c", _HOLDER, str(database)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        env=environment,
    )
    try:
        assert holder.stdout is not None
        assert holder.stdout.readline().strip() == b"held"
        owner = database_owner(database)
        assert owner is not None
        assert owner["pid"] == holder.pid
        with pytest.raises(DatabaseOwnedError):
            _ownership(database).acquire()
    finally:
        with holder:
            holder.kill()
            holder.wait(timeout=10)

    assert database_owner(database) is None
    ownership = _ownership(database)
    ownership.acquire()
    ownership.release()


def test_the_owner_payload_is_json_with_the_process_id(tmp_path: Path) -> None:
    database = tmp_path / "state.db"
    ownership = _ownership(database)
    ownership.acquire()
    try:
        payload = json.loads(runtime_paths.database_owner_lock_file(database).read_text())
        assert payload["pid"] == os.getpid()
        assert payload["database"] == str(database.resolve())
    finally:
        ownership.release()
