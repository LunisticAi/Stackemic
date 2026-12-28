from __future__ import annotations

import json
from pathlib import Path

from stackemic import GET, BaseModel, Stack, Stackemic
from stackemic.core.stacks.stack import register as register_surface  # type: ignore
from stackemic.runtime.codegen.artifacts import ensure_runtime_cache
from stackemic.runtime.codegen.catalog.cache import get_project_cache_dir_by_key
from stackemic.runtime.codegen.catalog.runtime_project import build_runtime_project_ref
from stackemic.tooling.testing.helpers import testing_database_for


def _read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def test_runtime_cache_includes_surface_with_superset_signature(tmp_path: Path, monkeypatch):
    cache_root = tmp_path / "cache"
    cache_root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(cache_root))
    monkeypatch.setenv("STACKEMIC_BASE_URL", "/api")

    class Runs(Stack(BaseModel)):
        __tablename__ = "runs"

        def get(self):
            return {"ok": True}

    class Blocks(Stack(BaseModel)):
        __tablename__ = "blocks"

        def get(self):
            return {"ok": True}

    signature = tuple(
        sorted(
            (
                f"{Runs.__module__}.{Runs.__name__}",
                f"{Blocks.__module__}.{Blocks.__name__}",
            )
        )
    )

    class Conversation(Stack(BaseModel)):
        __route__ = "runs/chat"

        @GET("stream/{message_run_id}")
        def stream(self, message_run_id: str):
            return {"id": message_run_id}

    register_surface(signature, Conversation)  # type: ignore[arg-type]

    app = Stackemic("app", stacks=[Runs], database=testing_database_for([Runs]))
    ensure_runtime_cache(
        app,
        [Runs],
        project_key="app",
        project_root=tmp_path,
        base_url="/api",
        force=True,
    )

    ref = build_runtime_project_ref(
        project_key="app",
        project_root=tmp_path,
    )
    project_dir = get_project_cache_dir_by_key(ref.key)
    openapi = _read_json(project_dir / "openapi.json")
    assert "/api/runs/chat/stream/{message_run_id}" in (openapi.get("paths") or {})
