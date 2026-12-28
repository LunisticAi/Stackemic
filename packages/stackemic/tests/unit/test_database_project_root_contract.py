from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.engine import make_url
from stackemic import POST, BaseModel, Session, Stack, Stackemic
from stackemic.databases import DatabaseBuildResult, DatabaseContext, SQLite
from stackemic.tooling.testing.helpers import LifespanTestClient


def _context(project_root: Path) -> DatabaseContext:
    return DatabaseContext(
        app_name="project-root-test",
        mode="test",
        project_root=project_root,
    )


def _sqlite(form: str, path: str) -> SQLite:
    if form == "db_path":
        return SQLite(path)
    if form == "db_url":
        return SQLite(db_url=f"sqlite:///{path}")
    if form == "plain_uri":
        return SQLite(db_url=f"sqlite:///{path}?uri=true")
    return SQLite(db_url=f"sqlite:///file:{path}?uri=true")


def _symlinked_directory(tmp_path: Path) -> tuple[Path, Path]:
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    link.symlink_to(real, target_is_directory=True)
    return real, link


def _write_marker(runtime: DatabaseBuildResult) -> None:
    with runtime.engine.begin() as connection:
        connection.execute(text("CREATE TABLE marker (value TEXT NOT NULL)"))
        connection.execute(text("INSERT INTO marker (value) VALUES ('attached')"))


def _markers(path: Path) -> list[str]:
    with closing(sqlite3.connect(path)) as connection:
        return [row[0] for row in connection.execute("SELECT value FROM marker")]


def test_sqlite_relative_path_is_anchored_to_database_context_project_root(
    tmp_path: Path,
    monkeypatch,
) -> None:
    project_root = tmp_path / "project"
    unrelated_cwd = tmp_path / "runtime-home"
    project_root.mkdir()
    unrelated_cwd.mkdir()
    monkeypatch.chdir(unrelated_cwd)

    runtime = SQLite("data/app.sqlite3").build(_context(project_root))

    assert Path(str(make_url(runtime.db_url).database)) == (project_root / "data/app.sqlite3")


def test_sqlite_relative_url_is_anchored_to_database_context_project_root(
    tmp_path: Path,
    monkeypatch,
) -> None:
    project_root = tmp_path / "project"
    unrelated_cwd = tmp_path / "runtime-home"
    project_root.mkdir()
    unrelated_cwd.mkdir()
    monkeypatch.chdir(unrelated_cwd)

    runtime = SQLite(db_url="sqlite:///data/app.sqlite3").build(_context(project_root))

    assert Path(str(make_url(runtime.db_url).database)) == (project_root / "data/app.sqlite3")


def test_prebuilt_relative_sqlite_runtime_cannot_bypass_project_root(
    tmp_path: Path,
    monkeypatch,
) -> None:
    project_root = tmp_path / "project"
    unrelated_cwd = tmp_path / "runtime-home"
    project_root.mkdir()
    (unrelated_cwd / "data").mkdir(parents=True)
    monkeypatch.chdir(unrelated_cwd)
    adapter = SQLite("data/app.sqlite3")
    prebuilt = adapter.build()
    with prebuilt.engine.begin() as connection:
        connection.execute(text("CREATE TABLE preserved (value TEXT NOT NULL)"))
        connection.execute(text("INSERT INTO preserved (value) VALUES ('untouched')"))
    wrong_target = unrelated_cwd / "data/app.sqlite3"
    before = wrong_target.read_bytes()

    with pytest.raises(
        RuntimeError,
        match="contextless file-backed SQLite runtime",
    ):
        adapter.build(_context(project_root))

    assert wrong_target.read_bytes() == before
    assert not (project_root / "data/app.sqlite3").exists()


@pytest.mark.parametrize("form", ["db_path", "db_url", "plain_uri", "file_uri"])
def test_prebuilt_sqlite_runtime_attaches_through_symlinked_absolute_path(
    tmp_path: Path,
    form: str,
) -> None:
    real, link = _symlinked_directory(tmp_path)
    project_root = real / "project"
    project_root.mkdir()
    adapter = _sqlite(form, str(link / "app.sqlite3"))
    prebuilt = adapter.build()

    attached = adapter.build(_context(project_root))

    assert attached.engine is prebuilt.engine
    assert attached.context == _context(project_root)
    _write_marker(attached)
    assert _markers(real / "app.sqlite3") == ["attached"]


@pytest.mark.parametrize("form", ["db_path", "db_url"])
def test_prebuilt_relative_sqlite_runtime_attaches_when_cwd_is_the_project_root(
    tmp_path: Path,
    monkeypatch,
    form: str,
) -> None:
    project_root = tmp_path / "project"
    (project_root / "data").mkdir(parents=True)
    monkeypatch.chdir(project_root)
    adapter = _sqlite(form, "data/app.sqlite3")
    adapter.build()

    attached = adapter.build(_context(project_root))

    _write_marker(attached)
    assert _markers(project_root / "data/app.sqlite3") == ["attached"]


def test_prebuilt_relative_sqlite_runtime_keeps_the_target_of_its_build_directory(
    tmp_path: Path,
    monkeypatch,
) -> None:
    project_root = tmp_path / "project"
    elsewhere = tmp_path / "elsewhere"
    (project_root / "data").mkdir(parents=True)
    (elsewhere / "data").mkdir(parents=True)
    monkeypatch.chdir(project_root)
    adapter = SQLite("data/app.sqlite3")
    adapter.build()
    monkeypatch.chdir(elsewhere)

    attached = adapter.build(_context(project_root))

    _write_marker(attached)
    assert _markers(project_root / "data/app.sqlite3") == ["attached"]
    assert not (elsewhere / "data/app.sqlite3").exists()


def test_prebuilt_relative_sqlite_runtime_cannot_attach_after_cwd_moves_to_project_root(
    tmp_path: Path,
    monkeypatch,
) -> None:
    project_root = tmp_path / "project"
    elsewhere = tmp_path / "elsewhere"
    (project_root / "data").mkdir(parents=True)
    (elsewhere / "data").mkdir(parents=True)
    monkeypatch.chdir(elsewhere)
    adapter = SQLite("data/app.sqlite3")
    adapter.build()
    monkeypatch.chdir(project_root)

    with pytest.raises(RuntimeError, match="contextless file-backed SQLite runtime"):
        adapter.build(_context(project_root))

    assert not (project_root / "data/app.sqlite3").exists()
    assert not (elsewhere / "data/app.sqlite3").exists()


def test_prebuilt_sqlite_url_with_tilde_cannot_attach_to_the_home_target(
    tmp_path: Path,
    monkeypatch,
) -> None:
    home = tmp_path / "home"
    project_root = tmp_path / "project"
    home.mkdir()
    project_root.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.chdir(project_root)
    adapter = SQLite(db_url="sqlite:///~/app.sqlite3")
    adapter.build()

    with pytest.raises(RuntimeError, match="contextless file-backed SQLite runtime"):
        adapter.build(_context(project_root))

    assert not (home / "app.sqlite3").exists()


@pytest.mark.parametrize("form", ["plain_uri", "file_uri"])
def test_prebuilt_relative_sqlite_uri_runtime_cannot_attach(
    tmp_path: Path,
    monkeypatch,
    form: str,
) -> None:
    project_root = tmp_path / "project"
    project_root.mkdir()
    monkeypatch.chdir(project_root)
    adapter = _sqlite(form, "app.sqlite3")
    adapter.build()

    with pytest.raises(RuntimeError, match="contextless file-backed SQLite runtime"):
        adapter.build(_context(project_root))

    assert not (project_root / "app.sqlite3").exists()


def test_prebuilt_sqlite_runtime_cannot_attach_after_its_symlink_is_retargeted(
    tmp_path: Path,
    monkeypatch,
) -> None:
    project_root = tmp_path / "project"
    other = tmp_path / "other"
    work = tmp_path / "work"
    (project_root / "data").mkdir(parents=True)
    other.mkdir()
    work.mkdir()
    (work / "data").symlink_to(project_root / "data", target_is_directory=True)
    monkeypatch.chdir(work)
    adapter = SQLite("data/app.sqlite3")
    adapter.build()
    (work / "data").unlink()
    (work / "data").symlink_to(other, target_is_directory=True)

    with pytest.raises(RuntimeError, match="contextless file-backed SQLite runtime"):
        adapter.build(_context(project_root))

    assert not (project_root / "data/app.sqlite3").exists()
    assert not (other / "app.sqlite3").exists()


def test_prebuilt_percent_encoded_sqlite_uri_cannot_attach_to_a_different_file(
    tmp_path: Path,
) -> None:
    project_root = tmp_path / "project"
    decoded = tmp_path / "a b"
    anchored = tmp_path / "anchored"
    project_root.mkdir()
    decoded.mkdir()
    anchored.mkdir()
    (tmp_path / "a%20b").symlink_to(anchored, target_is_directory=True)
    adapter = SQLite(db_url=f"sqlite:///file:{tmp_path}/a%20b/app.sqlite3?uri=true")
    prebuilt = adapter.build()
    with prebuilt.engine.connect():
        pass

    with pytest.raises(RuntimeError, match="contextless file-backed SQLite runtime"):
        adapter.build(_context(project_root))

    assert (decoded / "app.sqlite3").exists()
    assert not (anchored / "app.sqlite3").exists()


class AttachedNote(BaseModel):
    __tablename__ = "project_root_attached_notes"

    body: str


class AttachedNoteStack(Stack(AttachedNote)):
    @POST
    def create(self, body: str) -> dict[str, Any]:
        note = AttachedNote(body=body)
        Session.add(note)
        Session.flush()
        return {"id": note.id}


def test_app_boots_with_prebuilt_sqlite_under_symlinked_project_root(tmp_path: Path) -> None:
    real, link = _symlinked_directory(tmp_path)
    database = SQLite(str(link / "app.sqlite3"))
    database.build()
    api = Stackemic(
        "prebuilt-symlinked-sqlite",
        stacks=[AttachedNoteStack],
        database=database,
        mode="dev",
        project_root=link,
        policy_defaults={"auth": {"enabled": False, "required": False}},
    )

    with LifespanTestClient(api.app) as client:
        created = client.post("/project_root_attached_notes/create", json={"body": "kept"})

    assert created.status_code == 201, created.text
    with closing(sqlite3.connect(real / "app.sqlite3")) as connection:
        rows = connection.execute("SELECT body FROM project_root_attached_notes").fetchall()
    assert rows == [("kept",)]
