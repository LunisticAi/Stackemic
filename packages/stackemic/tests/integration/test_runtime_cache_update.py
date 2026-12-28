from __future__ import annotations

import json
from pathlib import Path

import pytest
from stackemic import BaseModel, Stack, Stackemic
from stackemic.runtime.codegen.artifacts import clear_runtime_cache, ensure_runtime_cache
from stackemic.runtime.codegen.catalog.cache import get_project_cache_dir_by_key
from stackemic.runtime.codegen.catalog.runtime_project import build_runtime_project_ref
from stackemic.runtime.devtools.devtools_view_cache import load_cached_devtools_view
from stackemic.tooling.testing.helpers import testing_database_for


def _read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def _project_dir(app_name: str, project_root: Path, models: list[type]) -> Path:
    ref = build_runtime_project_ref(project_key=app_name, project_root=project_root)
    return get_project_cache_dir_by_key(ref.key)


def test_runtime_cache_updates_on_route_change(tmp_path: Path, monkeypatch):
    cache_root = tmp_path / "cache"
    cache_root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(cache_root))
    monkeypatch.setenv("STACKEMIC_BASE_URL", "/api")

    class Item(Stack(BaseModel)):
        __tablename__ = "rc_route_items"
        __route__ = "things"

        def get(self) -> dict[str, bool]:
            return {"ok": True}

    app = Stackemic(
        "app",
        stacks=[Item],
        runtime_tools="dev",
        project_root=tmp_path,
        database=testing_database_for([Item]),
    )

    ensure_runtime_cache(
        app,
        [Item],
        project_key="app",
        project_root=tmp_path,
        base_url="/api",
        force=True,
    )

    project_dir = _project_dir("app", tmp_path, [Item])
    artifacts_path = project_dir / "stackemic.artifacts.json"
    meta_path = project_dir / "meta.json"
    assert artifacts_path.exists(), "stackemic.artifacts.json not written"
    first_meta = _read_json(meta_path)
    assert first_meta.get("source") == "runtime"
    first_updated = first_meta.get("updated_at")
    assert first_updated, "meta.updated_at not set on first write"

    payload = _read_json(artifacts_path)
    endpoints = list((payload.get("endpoints") or {}).values())
    assert any(
        str(endpoint.get("path")) in ("/things", "/api/things")
        and str(endpoint.get("method")) == "GET"
        for endpoint in endpoints
    )

    try:
        delattr(Item, "__route__")
    except Exception:
        Item.__route__ = None  # type: ignore

    clear_runtime_cache()

    ensure_runtime_cache(
        app,
        [Item],
        project_key="app",
        project_root=tmp_path,
        base_url="/api",
        force=True,
    )

    second_meta = _read_json(meta_path)
    second_updated = second_meta.get("updated_at")
    assert second_updated and second_updated >= first_updated

    payload2 = _read_json(artifacts_path)
    endpoints2 = list((payload2.get("endpoints") or {}).values())
    assert any(
        str(endpoint.get("path")) in ("/rc_route_items", "/api/rc_route_items")
        and str(endpoint.get("method")) == "GET"
        for endpoint in endpoints2
    )


def test_runtime_cache_stack_artifacts_include_stack_docs(tmp_path: Path, monkeypatch):
    cache_root = tmp_path / "cache"
    cache_root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(cache_root))
    monkeypatch.setenv("STACKEMIC_BASE_URL", "/api")

    class DocumentedItem(Stack(BaseModel)):
        """Runtime stack summary."""

        __tablename__ = "runtime_documented_items"

        def get(self) -> dict[str, bool]:
            """Get docstring route."""
            return {"ok": True}

    app = Stackemic(
        "app",
        stacks=[DocumentedItem],
        runtime_tools="dev",
        project_root=tmp_path,
        database=testing_database_for([DocumentedItem]),
    )

    ensure_runtime_cache(
        app,
        [DocumentedItem],
        project_key="app",
        project_root=tmp_path,
        base_url="/api",
        force=True,
    )

    project_dir = _project_dir("app", tmp_path, [DocumentedItem])
    artifacts = _read_json(project_dir / "stackemic.artifacts.json")
    assert artifacts.get("version") == 3
    stacks = artifacts.get("stacks") if isinstance(artifacts.get("stacks"), dict) else {}
    models = artifacts.get("models") if isinstance(artifacts.get("models"), dict) else {}

    assert stacks
    assert models
    model_payload = next(
        (entry for entry in models.values() if entry.get("name") == "DocumentedItem"),
        None,
    )
    stack_payload = next(
        (entry for entry in stacks.values() if entry.get("model_name") == "DocumentedItem"),
        None,
    )

    assert model_payload is not None
    assert stack_payload is not None
    assert "summary" in stack_payload
    assert "description" in stack_payload
    assert model_payload["summary"] == "Runtime stack summary."
    assert model_payload["description"] == ""
    assert stack_payload["summary"] == "Runtime stack summary."
    assert stack_payload["description"] == ""


def test_runtime_cache_generation_fail_fast(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(tmp_path / "cache"))

    class Item(Stack(BaseModel)):
        __tablename__ = "rc_fail_items"

        def get(self) -> dict[str, bool]:
            return {"ok": True}

    app = Stackemic(
        "app",
        stacks=[Item],
        runtime_tools="dev",
        project_root=tmp_path,
        database=testing_database_for([Item]),
    )
    from stackemic.runtime.codegen.artifacts import cache as runtime_cache_mod

    monkeypatch.setattr(
        runtime_cache_mod,
        "build_openapi_payload",
        lambda *args, **kwargs: (_ for _ in ()).throw(ValueError("boom")),
    )

    with pytest.raises(RuntimeError, match="runtime cache generation failed"):
        ensure_runtime_cache(
            app,
            [Item],
            project_key="app",
            project_root=tmp_path,
            base_url="/api",
            force=True,
        )


def test_runtime_cache_reuses_project_bucket_when_stack_targets_change(tmp_path: Path, monkeypatch):
    cache_root = tmp_path / "cache"
    cache_root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(cache_root))
    monkeypatch.setenv("STACKEMIC_BASE_URL", "/api")

    class Item(Stack(BaseModel)):
        __tablename__ = "rc_reuse_items"

        def get(self) -> dict[str, bool]:
            return {"ok": True}

    class Extra(Stack(BaseModel)):
        __tablename__ = "rc_reuse_extra"

        def get(self) -> dict[str, bool]:
            return {"ok": True}

    app = Stackemic(
        "app",
        stacks=[Item],
        runtime_tools="dev",
        project_root=tmp_path,
        database=testing_database_for([Item]),
    )

    ensure_runtime_cache(
        app,
        [Item],
        project_key="app",
        project_root=tmp_path,
        base_url="/api",
        force=True,
    )
    first_dir = _project_dir("app", tmp_path, [Item])

    ensure_runtime_cache(
        app,
        [Item, Extra],
        project_key="app",
        project_root=tmp_path,
        base_url="/api",
        force=True,
    )
    second_dir = _project_dir("app", tmp_path, [Item, Extra])

    assert first_dir == second_dir
    assert (second_dir / "stackemic.artifacts.json").exists()


def test_runtime_cache_with_runtime_instance_writes_devtools_view(tmp_path: Path, monkeypatch):
    cache_root = tmp_path / "cache"
    cache_root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(cache_root))
    monkeypatch.setenv("STACKEMIC_BASE_URL", "/api")

    class Item(Stack(BaseModel)):
        __tablename__ = "devtools_items"

        def get(self) -> dict[str, bool]:
            return {"ok": True}

    app = Stackemic(
        "devtools-test",
        stacks=[Item],
        runtime_tools="dev",
        project_root=tmp_path,
        database=testing_database_for([Item]),
    )

    ensure_runtime_cache(
        app,
        [Item],
        project_key="devtools-test",
        project_root=tmp_path,
        base_url="/api",
        force=True,
        runtime_instance=app,
    )

    assert app.project_key == "devtools-test"
    graph, cache_error = load_cached_devtools_view(app.runtime_project_ref.key)
    assert graph is not None, "devtools_view.json was not written"
    assert cache_error is None
    assert graph["version"] == 5
    assert "endpoints" in graph
    assert "models" in graph
    assert "stacks" in graph
    assert "adapters" in graph
    assert isinstance(graph["app_graph"], dict)
    assert "generated_at" in graph

    endpoints = graph.get("endpoints", {})
    assert any("devtools_items" in str(e.get("path", "")) for e in endpoints.values()), (
        "Expected endpoint in devtools graph"
    )

    del app
    clear_runtime_cache()


def test_runtime_cache_without_runtime_instance_skips_devtools_view(tmp_path: Path, monkeypatch):
    cache_root = tmp_path / "cache"
    cache_root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(cache_root))
    monkeypatch.setenv("STACKEMIC_BASE_URL", "/api")

    class Item(Stack(BaseModel)):
        __tablename__ = "no_runtime_items"

        def get(self) -> dict[str, bool]:
            return {"ok": True}

    ensure_runtime_cache(
        Stack,
        [Item],
        project_key="no-runtime-app",
        project_root=tmp_path,
        base_url="/api",
        force=True,
    )

    from stackemic.runtime.codegen.catalog.runtime_project import build_runtime_project_ref

    ref = build_runtime_project_ref(project_key="no-runtime-app", project_root=tmp_path)
    graph, cache_error = load_cached_devtools_view(ref.key)
    assert graph is None, "devtools_view.json should not exist without runtime_instance"
    assert cache_error == "artifact_cache_missing"
