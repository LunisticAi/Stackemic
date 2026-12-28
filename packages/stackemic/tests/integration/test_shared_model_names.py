"""Applications of one process can have models with the same name in development."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from stackemic import GET, BaseModel, Constellation, Stack, Stackemic
from stackemic.databases import SQLite
from stackemic.runtime.codegen.catalog.cache import get_project_cache_dir_by_key
from stackemic.runtime.internal.devtools import refresh_runtime_artifacts
from starlette.testclient import TestClient

pytestmark = pytest.mark.integration


@pytest.fixture(autouse=True)
def _base_model_is_unchanged(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.delenv("STACKEMIC_RUNTIME_CACHE_DISABLE", raising=False)
    before = dict(vars(BaseModel))
    yield
    after = dict(vars(BaseModel))
    for name in after.keys() - before.keys():
        delattr(BaseModel, name)
    assert after == before


def _app(
    root: Path,
    name: str,
    *children: Stackemic,
    board_first: bool = True,
    **options: Any,
) -> Stackemic:
    """Return an application with its own `Note` and `Board` classes."""

    class Note(BaseModel):
        __tablename__ = f"{name}_notes"
        __annotations__ = {f"{name}_title": str}

    class NoteApi(Stack(Note)):  # type: ignore[misc]
        @GET("ping", auth=False)
        def ping(self) -> str:
            return f"{name} note"

    class Board(Stack(BaseModel)):  # type: ignore[misc]
        __tablename__ = f"{name}_boards"

        @GET("ping", auth=False)
        def ping(self) -> str:
            return f"{name} board"

    return Stackemic(
        name,
        stacks=[Board, NoteApi] if board_first else [NoteApi, Board],
        apps=list(children),
        apps_modes={child.name: "preserve" for child in children},
        database=SQLite(str(root / f"{name}.db")),
        project_root=str(root / name),
        mode="dev",
        **options,
    )


def _openapi(app: Stackemic) -> dict[str, Any]:
    folder = get_project_cache_dir_by_key(app.runtime_project_ref.key)
    return json.loads((folder / "openapi.json").read_text(encoding="utf-8"))


def _assert_own_artifacts(*apps: Stackemic) -> None:
    for app in apps:
        document = _openapi(app)
        assert f"{app.name}_title" in document["components"]["schemas"]["Note"]["properties"]
        assert sorted(document["paths"]) == [f"/{app.name}_boards/ping", f"/{app.name}_notes/ping"]


@pytest.mark.parametrize("board_first", [True, False])
def test_a_host_serves_preserve_children_with_the_same_model_names(
    tmp_path: Path, board_first: bool
) -> None:
    children = [_app(tmp_path, name, board_first=board_first) for name in ("first", "second")]
    host = _app(tmp_path, "host", *children, board_first=board_first)

    with TestClient(host.app) as client:
        assert client.get("/host_notes/ping").json() == "host note"
        for child in children:
            served = client.get(f"/apps/{child.name}/{child.name}_notes/ping")
            assert served.json() == f"{child.name} note"

    _assert_own_artifacts(*children, host)


def test_two_applications_of_one_process_have_the_same_model_names(tmp_path: Path) -> None:
    apps = [_app(tmp_path, name) for name in ("one", "two")]

    for app in apps:
        with TestClient(app.app) as client:
            assert client.get(f"/{app.name}_notes/ping").json() == f"{app.name} note"

    _assert_own_artifacts(*apps)


def test_an_export_keeps_the_primary_model_of_a_constellation(tmp_path: Path) -> None:
    class Owner(BaseModel):
        __tablename__ = "export_owners"

        name: str

    class History(Constellation):
        __tablename__ = "{primary}_export_history"

        @GET("latest", auth=False)
        def latest(self) -> str:
            return "latest"

    class Board(Stack(BaseModel)):  # type: ignore[misc]
        __tablename__ = "export_boards"

        @GET("ping", auth=False)
        def ping(self) -> str:
            return "board"

    app = Stackemic(
        "constellation-export",
        stacks=[Board, Stack(Owner, History)],
        database=SQLite(str(tmp_path / "export.db")),
        project_root=str(tmp_path),
        mode="dev",
    )
    assert History._primary_model is Owner

    refresh_runtime_artifacts(app)

    assert History._primary_model is Owner
    assert "/owner_export_history/latest" in _openapi(app)["paths"]


def test_a_model_can_have_an_endpoint_with_the_name_of_an_unrelated_model(tmp_path: Path) -> None:
    class Author(BaseModel):
        __tablename__ = "export_authors"

        name: str

        @GET("comment", auth=False)
        def comment(self) -> str:
            return "author comment"

    class Comment(BaseModel):
        __tablename__ = "export_comments"

        text: str

        @GET("ping", auth=False)
        def ping(self) -> str:
            return "comment"

    app = Stackemic(
        "unrelated-export",
        stacks=[Stack(Author), Stack(Comment)],
        database=SQLite(str(tmp_path / "unrelated.db")),
        project_root=str(tmp_path),
        mode="dev",
    )

    with TestClient(app.app) as client:
        assert client.get("/export_authors/comment").json() == "author comment"

    assert Author.get_model_namespaces() == {}
