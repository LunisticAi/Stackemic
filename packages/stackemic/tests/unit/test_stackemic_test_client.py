from __future__ import annotations

import os
from pathlib import Path

import pytest
from stackemic import GET, BaseModel, Stack
from stackemic.databases import SQLite
from stackemic.tooling.testing import StackemicTestClient, write_initial_revision


class ClientItem(BaseModel):
    __tablename__ = "test_client_items"
    id: int
    name: str

    @GET("")
    def list_items(self) -> list[dict[str, str]]:
        return [{"name": "isolated"}]


def _starlette_adapter():
    pytest.importorskip("stackemic.adapters.starlette")
    from stackemic.adapters.starlette import StarletteAdapter

    return StarletteAdapter()


def test_stackemic_test_client_executes_http_route_with_isolated_identity() -> None:
    with StackemicTestClient(
        "shop",
        stacks=[Stack(ClientItem)],
        prefix="/api",
        adapters=[_starlette_adapter()],
        policy_defaults={"auth": {"enabled": False}},
    ) as client:
        response = client.get("/api/test_client_items")

        assert response.status_code == 200
        assert response.json() == [{"name": "isolated"}]
        assert client.stackemic is not None
        assert client.stackemic.runtime_state.status == "ready"
        assert client.stackemic.runtime_project_ref.key.startswith("test-")
        assert client.stackemic.runtime_project_ref.project_root != Path.cwd().resolve()
        assert os.environ["STACKEMIC_CACHE_DIR"].startswith(str(client.runtime_root))
        assert os.environ["STACKEMIC_RUNTIME_REGISTRY_DIR"].startswith(str(client.runtime_root))


def test_stackemic_test_client_restores_process_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", "/tmp/original-stackemic-cache")
    monkeypatch.setenv("STACKEMIC_RUNTIME_REGISTRY_DIR", "/tmp/original-stackemic-runtimes")

    with StackemicTestClient(
        "shop",
        stacks=[Stack(ClientItem)],
        adapters=[_starlette_adapter()],
        policy_defaults={"auth": {"enabled": False}},
    ) as client:
        runtime_root = client.runtime_root
        assert runtime_root is not None
        assert os.environ["STACKEMIC_CACHE_DIR"] != "/tmp/original-stackemic-cache"
        assert os.environ["STACKEMIC_RUNTIME_REGISTRY_DIR"] != "/tmp/original-stackemic-runtimes"

    assert os.environ["STACKEMIC_CACHE_DIR"] == "/tmp/original-stackemic-cache"
    assert os.environ["STACKEMIC_RUNTIME_REGISTRY_DIR"] == "/tmp/original-stackemic-runtimes"
    assert runtime_root is not None
    assert not runtime_root.exists()


def test_stackemic_test_client_restores_environment_when_startup_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", "/tmp/original-stackemic-cache")
    harness = StackemicTestClient(
        "broken",
        stacks=[],
        adapters=[_starlette_adapter()],
    )

    with pytest.raises(ValueError):
        with harness:
            pass

    assert os.environ["STACKEMIC_CACHE_DIR"] == "/tmp/original-stackemic-cache"
    assert harness.runtime_root is not None
    assert not harness.runtime_root.exists()


def test_stackemic_test_client_preserves_explicit_project_key_and_cache_dir(
    tmp_path: Path,
) -> None:
    cache_dir = tmp_path / "cache"

    with StackemicTestClient(
        "shop",
        stacks=[Stack(ClientItem)],
        project_key="explicit-test-key",
        cache_dir=cache_dir,
        adapters=[_starlette_adapter()],
        policy_defaults={"auth": {"enabled": False}},
    ) as client:
        assert client.stackemic is not None
        assert client.stackemic.runtime_project_ref.key == "explicit-test-key"
        assert os.environ["STACKEMIC_CACHE_DIR"] == str(cache_dir.resolve())


def test_stackemic_test_client_initializes_explicit_sqlite_database() -> None:
    with StackemicTestClient(
        "shop",
        stacks=[Stack(ClientItem)],
        database=SQLite(),
        prefix="/api",
        adapters=[_starlette_adapter()],
        policy_defaults={"auth": {"enabled": False}},
    ) as client:
        response = client.get("/api/test_client_items")

    assert response.status_code == 200
    assert response.json() == [{"name": "isolated"}]


def test_stackemic_test_client_rejects_overlapping_environment_ownership() -> None:
    options = {
        "stacks": [Stack(ClientItem)],
        "adapters": [_starlette_adapter()],
        "policy_defaults": {"auth": {"enabled": False}},
    }
    with StackemicTestClient("first", **options) as first:
        with pytest.raises(RuntimeError, match="Concurrent StackemicTestClient"):
            with StackemicTestClient("second", **options):
                pass
        assert first.get("/test_client_items").status_code == 200


def test_removed_legacy_testing_helpers_are_not_exported() -> None:
    import stackemic.tooling.testing as testing

    assert not hasattr(testing, "create_starlette_app")
    assert not hasattr(testing, "clear_all_instances")


def test_write_initial_revision_autogenerates_the_first_revision(tmp_path: Path) -> None:
    from stackemic import Stackemic

    app = Stackemic(
        "revision-app",
        stacks=[Stack(ClientItem)],
        database=SQLite(str(tmp_path / "app.db")),
        project_root=tmp_path,
    )

    path = write_initial_revision(app)

    assert path.parent == tmp_path / "migrations" / "versions"
    assert "test_client_items" in path.read_text(encoding="utf-8")
    with pytest.raises(RuntimeError, match="already holds revisions"):
        write_initial_revision(app)


def test_client_with_a_file_database_starts_from_a_revision(tmp_path: Path) -> None:
    database_path = tmp_path / "app.db"

    with StackemicTestClient(
        "shop",
        stacks=[Stack(ClientItem)],
        database=SQLite(str(database_path)),
        adapters=[_starlette_adapter()],
        policy_defaults={"auth": {"enabled": False}},
    ) as client:
        assert client.runtime_root is not None
        versions = client.runtime_root / "project" / "migrations" / "versions"
        assert len(list(versions.glob("*.py"))) == 1
        assert client.get("/test_client_items").status_code == 200

    import sqlite3
    from contextlib import closing

    with closing(sqlite3.connect(database_path)) as connection:
        assert connection.execute(
            "SELECT name FROM sqlite_master WHERE name = 'test_client_items'"
        ).fetchall()


def test_write_initial_revision_writes_the_alembic_files_and_one_revision(tmp_path: Path) -> None:
    from stackemic import Stackemic

    app = Stackemic(
        "revision-helper",
        stacks=[Stack(ClientItem)],
        database=SQLite(str(tmp_path / "app.db")),
        project_root=tmp_path,
    )
    try:
        written = write_initial_revision(app)

        assert written.parent == tmp_path / "migrations" / "versions"
        assert "test_client_items" in written.read_text(encoding="utf-8")
        assert (tmp_path / "alembic.ini").is_file()
        assert (tmp_path / "migrations" / "env.py").is_file()
        with pytest.raises(RuntimeError, match="already holds revisions"):
            write_initial_revision(app)
    finally:
        app.database_runtime.engine.dispose()
