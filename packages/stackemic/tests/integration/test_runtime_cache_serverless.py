from pathlib import Path

from stackemic import BaseModel, Stack, Stackemic
from stackemic.runtime.codegen.artifacts import ensure_runtime_cache
from stackemic.runtime.codegen.catalog.cache import get_project_cache_dir_by_key
from stackemic.runtime.codegen.catalog.runtime_project import build_runtime_project_ref
from stackemic.tooling.testing.helpers import testing_database_for


def _project_dir(app_name: str, project_root: Path, models: list[type]) -> Path:
    ref = build_runtime_project_ref(project_key=app_name, project_root=project_root)
    return get_project_cache_dir_by_key(ref.key)


def test_runtime_cache_serverless(tmp_path: Path, monkeypatch):
    cache_root = tmp_path / "cache"
    cache_root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(cache_root))
    monkeypatch.setenv("STACKEMIC_BASE_URL", "/api")

    class Item(Stack(BaseModel)):
        __tablename__ = "serverless_cache_items"
        __route__ = "items"

        def list(self):
            return []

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
    assert artifacts_path.exists()
    payload = artifacts_path.read_text(encoding="utf-8")
    assert "Item" in payload
