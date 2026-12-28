from __future__ import annotations

import json
from pathlib import Path

from stackemic import GET, STREAM, BaseModel, Stack, Stackemic
from stackemic.core.stacks.stack import register as register_surface  # type: ignore
from stackemic.runtime.codegen.artifacts import ensure_runtime_cache
from stackemic.runtime.codegen.catalog.cache import get_project_cache_dir_by_key
from stackemic.runtime.codegen.catalog.runtime_project import build_runtime_project_ref
from stackemic.tooling.testing.helpers import testing_database_for


def _read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def _project_dir(app_name: str, project_root: Path, models: list[type]) -> Path:
    ref = build_runtime_project_ref(project_key=app_name, project_root=project_root)
    return get_project_cache_dir_by_key(ref.key)


def test_runtime_cache_includes_late_surface(tmp_path: Path, monkeypatch):
    cache_root = tmp_path / "cache"
    cache_root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(cache_root))
    monkeypatch.setenv("STACKEMIC_BASE_URL", "/api")

    class Runs(Stack(BaseModel)):
        __tablename__ = "runs"

        def get(self):
            return {"ok": True}

    signature = (f"{Runs.__module__}.{Runs.__name__}",)

    class ConversationSurface(Stack(BaseModel)):
        __route__ = "runs/chat"

        @STREAM
        @GET("stream/{message_run_id}")
        def chat_stream(self, message_run_id: str):
            return {"ok": True, "id": message_run_id}

    register_surface(signature, ConversationSurface)  # type: ignore[arg-type]

    app = Stackemic(
        "app",
        stacks=[Runs],
        runtime_tools="dev",
        project_root=tmp_path,
        database=testing_database_for([Runs]),
    )
    ensure_runtime_cache(
        app,
        [Runs],
        project_key="app",
        project_root=tmp_path,
        base_url="/api",
        force=True,
    )

    project_dir = _project_dir("app", tmp_path, [Runs])
    openapi = _read_json(project_dir / "openapi.json")
    paths = set((openapi.get("paths") or {}).keys())
    assert "/api/runs/chat/stream/{message_run_id}" in paths

    router = _read_json(project_dir / "router.json")
    surfaces = router.get("surfaces") or []
    assert any(surface.get("route") == "runs/chat" for surface in surfaces)


def test_runtime_cache_router_routes_keep_structured_docs(tmp_path: Path, monkeypatch):
    cache_root = tmp_path / "cache"
    cache_root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(cache_root))
    monkeypatch.setenv("STACKEMIC_BASE_URL", "/api")

    class SurfaceModel(Stack(BaseModel)):
        __tablename__ = "cache_surface_model"

        def get(self):
            """Root surface docstring."""
            return {"ok": True}

    app = Stackemic(
        "app",
        stacks=[SurfaceModel],
        runtime_tools="dev",
        project_root=tmp_path,
        database=testing_database_for([SurfaceModel]),
    )

    ensure_runtime_cache(
        app,
        [SurfaceModel],
        project_key="app",
        project_root=tmp_path,
        base_url="/api",
        force=True,
    )

    project_dir = _project_dir("app", tmp_path, [SurfaceModel])
    router = _read_json(project_dir / "router.json")

    methods = []
    primary = router.get("primary") if isinstance(router.get("primary"), dict) else {}
    methods.extend(
        (primary.get("methods") or {}).values() if isinstance(primary.get("methods"), dict) else []
    )

    assert methods

    sample = methods[0]
    if sample.get("doc") is not None:
        assert isinstance(sample.get("doc"), dict)
        assert "summary" in sample.get("doc")
        assert "description" in sample.get("doc")
