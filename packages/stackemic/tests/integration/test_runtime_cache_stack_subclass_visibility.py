from __future__ import annotations

import json
from pathlib import Path

from stackemic import GET, BaseModel, Stack, Stackemic
from stackemic.runtime.codegen.catalog.cache import get_project_cache_dir_by_key
from stackemic.runtime.devtools.devtools_view import compile_devtools_view
from stackemic.tooling.testing.helpers import LifespanTestClient, testing_database_for


def _read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def _read_runtime_topology(path: Path) -> dict:
    return _read_json(path / "runtime_topology.json")


def test_runtime_cache_keeps_stack_subclasses_with_shared_basemodel(tmp_path: Path, monkeypatch):
    cache_root = tmp_path / "cache"
    cache_root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(cache_root))
    monkeypatch.setenv("STACKEMIC_BASE_URL", "/api")
    monkeypatch.delenv("STACKEMIC_RUNTIME_CACHE_DISABLE", raising=False)

    class DebugOps(Stack(BaseModel)):
        __tablename__ = "debug_meta"
        __route__ = "debug"

        @GET("ping")
        def ping(self):
            return {"ok": True}

    class HealthOps(Stack(BaseModel)):
        __tablename__ = "health_meta"
        __route__ = "health"

        @GET("status")
        def status(self):
            return {"status": "ok"}

    app = Stackemic(
        "app",
        stacks=[DebugOps, HealthOps],
        prefix="/api",
        runtime_tools="dev",
        project_root=tmp_path,
        database=testing_database_for([DebugOps, HealthOps]),
    )

    with LifespanTestClient(app.app):
        pass

    runtime_ref = app.runtime_project_ref
    assert runtime_ref is not None

    project_dir = get_project_cache_dir_by_key(runtime_ref.key)
    artifacts = _read_json(project_dir / "stackemic.artifacts.json")

    endpoints = artifacts.get("endpoints") or {}
    endpoint_paths = {str(spec.get("path") or "") for spec in endpoints.values()}
    assert "/api/debug/ping" in endpoint_paths
    assert "/api/health/status" in endpoint_paths

    stack_ids = set((artifacts.get("stacks") or {}).keys())
    assert any(stack_id.endswith(":DebugOps") for stack_id in stack_ids)
    assert any(stack_id.endswith(":HealthOps") for stack_id in stack_ids)

    topology = _read_runtime_topology(project_dir)
    compiled = compile_devtools_view(artifacts, topology)
    debug_python = compiled["endpoints"]["DebugOps_ping"]["snippets"]["python"]
    health_python = compiled["endpoints"]["HealthOps_status"]["snippets"]["python"]

    assert f"from {__name__} import DebugOps" in debug_python
    assert "DebugOps.ping()" in debug_python
    assert "runtime.synthetic" not in debug_python

    assert f"from {__name__} import HealthOps" in health_python
    assert "HealthOps.status()" in health_python
    assert "runtime.synthetic" not in health_python
