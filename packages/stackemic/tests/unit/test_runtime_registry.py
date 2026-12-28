from __future__ import annotations

import re

import pytest
from stackemic.paths.cache import runtime_registry_root
from stackemic.runtime.codegen.catalog.cache import (
    cache_project_json_by_key,
    get_project_cache_dir_by_key,
)
from stackemic.runtime.codegen.catalog.runtime_registry import (
    build_runtime_instance_id,
    delete_dead_runtime_instances,
    delete_runtime_instance,
    iter_runtime_instances,
    load_runtime_instance,
    register_runtime_instance,
    set_runtime_artifact_signal,
    touch_runtime_instance,
    validate_loopback_origin,
)


def test_validate_loopback_origin_accepts_only_loopback_http_origin():
    assert validate_loopback_origin("http://127.0.0.1:8000") == "http://127.0.0.1:8000"
    assert validate_loopback_origin("http://localhost:8001") == "http://localhost:8001"
    assert validate_loopback_origin("http://[::1]:8002") == "http://[::1]:8002"
    assert validate_loopback_origin("http://10.0.0.1:8000") is None
    assert validate_loopback_origin("https://127.0.0.1:8000") is None
    assert validate_loopback_origin("http://127.0.0.1") is None
    assert validate_loopback_origin("http://127.0.0.1:8000/abc") is None


def test_register_write_read_set_artifact_signal_and_delete_runtime_instance(tmp_path, monkeypatch):
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(tmp_path / "cache"))

    path = register_runtime_instance(
        project_key="app-1234",
        app_name="app",
        project_root="/workspace/demo",
        origin="http://127.0.0.1:8000",
        pid=4242,
        db_url="sqlite:///workspace/demo.db",
    )
    assert path.exists()
    assert path.parent == runtime_registry_root()
    loaded = load_runtime_instance("app-1234", "app-1234:4242")
    assert loaded is not None
    assert loaded["instance_id"] == "app-1234:4242"
    assert loaded["origin"] == "http://127.0.0.1:8000"
    assert loaded["project_root"] == "/workspace/demo"
    assert loaded["project_key"] == "app-1234"
    assert loaded["db_url"] == "sqlite:///workspace/demo.db"
    assert loaded["cache_dir"] == str(get_project_cache_dir_by_key("app-1234"))

    updated = set_runtime_artifact_signal(
        project_key="app-1234",
        pid=4242,
        artifacts_etag="etag-123",
        artifacts_updated_at="2026-04-17T12:00:00Z",
    )
    assert updated is not None
    assert updated["artifacts_etag"] == "etag-123"
    assert updated["artifacts_updated_at"] == "2026-04-17T12:00:00Z"

    delete_runtime_instance("app-1234", "app-1234:4242")
    assert load_runtime_instance("app-1234", "app-1234:4242") is None


@pytest.mark.parametrize("forbidden", [":", "<", ">", '"', "/", "\\", "|", "?", "*"])
def test_runtime_registry_uses_portable_filename_for_full_lifecycle(
    forbidden: str,
    tmp_path,
    monkeypatch,
) -> None:
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(tmp_path / "cache"))
    project_key = f"headharm{forbidden}server"
    instance_id = build_runtime_instance_id(project_key, 26936)

    path = register_runtime_instance(
        project_key=project_key,
        app_name="headharm",
        project_root=str(tmp_path / "workspace"),
        origin="http://127.0.0.1:8765",
        pid=26936,
    )

    assert re.fullmatch(r"[0-9a-f]{64}\.json", path.name)
    registered = load_runtime_instance(project_key, instance_id)
    assert registered is not None
    assert registered["instance_id"] == instance_id

    heartbeat = touch_runtime_instance(
        project_key=project_key,
        instance_id=instance_id,
        pid=26936,
    )
    assert heartbeat is not None
    assert heartbeat["instance_id"] == instance_id
    assert load_runtime_instance(project_key, instance_id) == heartbeat

    delete_runtime_instance(project_key, instance_id)
    assert load_runtime_instance(project_key, instance_id) is None


def test_iter_runtime_instances_enumerates_recorded_instances(tmp_path, monkeypatch):
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(tmp_path / "cache"))

    register_runtime_instance(
        project_key="app-a",
        app_name="a",
        project_root="/a",
        origin="http://127.0.0.1:8001",
        pid=1111,
    )
    register_runtime_instance(
        project_key="app-b",
        app_name="b",
        project_root="/b",
        origin="http://localhost:8002",
        pid=2222,
    )
    records = list(iter_runtime_instances())
    assert len(records) == 2
    assert {r["instance_id"] for r in records} == {"app-a:1111", "app-b:2222"}


def test_delete_dead_runtime_instances_keeps_live_and_foreign_records(tmp_path, monkeypatch):
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(tmp_path / "cache"))
    for project_key, pid in (("app-a", 1111), ("app-a", 2222), ("app-b", 3333)):
        register_runtime_instance(
            project_key=project_key,
            app_name=project_key,
            project_root="/a",
            origin="http://127.0.0.1:8001",
            pid=pid,
        )

    delete_dead_runtime_instances("app-a", is_alive=lambda pid: pid == 1111)

    # An idle live runtime keeps its record, whatever its age.
    assert {r["instance_id"] for r in iter_runtime_instances()} == {"app-a:1111", "app-b:3333"}


def test_registrations_stay_in_one_registry_when_projects_use_their_own_cache(
    tmp_path, monkeypatch
):
    registry = tmp_path / "registry"
    monkeypatch.setenv("STACKEMIC_RUNTIME_REGISTRY_DIR", str(registry))

    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(tmp_path / "project-a" / ".cache"))
    register_runtime_instance(
        project_key="app-a",
        app_name="a",
        project_root=str(tmp_path / "project-a"),
        origin="http://127.0.0.1:8001",
        pid=1111,
    )
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(tmp_path / "project-b" / ".cache"))
    register_runtime_instance(
        project_key="app-b",
        app_name="b",
        project_root=str(tmp_path / "project-b"),
        origin="http://127.0.0.1:8002",
        pid=2222,
    )

    assert sorted(path.parent for path in registry.glob("*.json")) == [registry, registry]
    assert not list((tmp_path / "project-a").rglob("runtimes"))
    records = {record["instance_id"]: record for record in iter_runtime_instances()}
    assert set(records) == {"app-a:1111", "app-b:2222"}
    assert records["app-a:1111"]["cache_dir"] == str(
        (tmp_path / "project-a" / ".cache").resolve() / "projects" / "app-a"
    )
    assert records["app-b:2222"]["cache_dir"] == str(
        (tmp_path / "project-b" / ".cache").resolve() / "projects" / "app-b"
    )


def test_iter_runtime_instances_ignores_unreadable_and_foreign_files(tmp_path, monkeypatch):
    registry = tmp_path / "registry"
    monkeypatch.setenv("STACKEMIC_RUNTIME_REGISTRY_DIR", str(registry))
    register_runtime_instance(
        project_key="app-a",
        app_name="a",
        project_root="/a",
        origin="http://127.0.0.1:8001",
        pid=1111,
    )
    (registry / "broken.json").write_text("{", encoding="utf-8")
    (registry / "list.json").write_text("[]", encoding="utf-8")
    (registry / "notes.txt").write_text("ignored", encoding="utf-8")

    assert [record["instance_id"] for record in iter_runtime_instances()] == ["app-a:1111"]


def test_build_runtime_instance_id_is_deterministic():
    assert build_runtime_instance_id("app-key", 9001) == "app-key:9001"
    assert build_runtime_instance_id("app-key", 9001) == build_runtime_instance_id("app-key", 9001)


def test_reject_non_loopback_origin_for_registration(tmp_path, monkeypatch):
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(tmp_path / "cache"))

    try:
        register_runtime_instance(
            project_key="app-err",
            app_name="err",
            project_root="/bad",
            origin="http://10.0.0.1:9000",
            pid=1,
        )
        assert False, "expected ValueError for non-loopback origin"
    except ValueError:
        pass


def test_register_runtime_instance_reads_cached_artifact_signal(tmp_path, monkeypatch):
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(tmp_path / "cache"))

    cache_project_json_by_key(
        "app-xyz",
        "stackemic.artifacts",
        {
            "version": 2,
            "generated_at": "2026-04-17T12:30:00Z",
            "etag": "artifact-etag-123",
        },
    )
    register_runtime_instance(
        project_key="app-xyz",
        app_name="app",
        project_root="/workspace/demo",
        origin="http://127.0.0.1:8123",
        pid=9999,
    )
    loaded = load_runtime_instance("app-xyz", "app-xyz:9999")
    assert loaded is not None
    assert loaded["artifacts_etag"] == "artifact-etag-123"
    assert loaded["artifacts_updated_at"] == "2026-04-17T12:30:00Z"


def test_register_runtime_instance_preserves_existing_db_url_when_missing(tmp_path, monkeypatch):
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(tmp_path / "cache"))

    register_runtime_instance(
        project_key="app-preserve",
        app_name="app",
        project_root="/workspace/demo",
        origin="http://127.0.0.1:8123",
        pid=9999,
        db_url="sqlite:///preserve.db",
    )
    register_runtime_instance(
        project_key="app-preserve",
        app_name="app",
        project_root="/workspace/demo",
        origin="http://127.0.0.1:8123",
        pid=9999,
        db_url=None,
    )

    loaded = load_runtime_instance("app-preserve", "app-preserve:9999")
    assert loaded is not None
    assert loaded["db_url"] == "sqlite:///preserve.db"
