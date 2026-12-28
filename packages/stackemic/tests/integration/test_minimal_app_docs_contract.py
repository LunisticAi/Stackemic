from __future__ import annotations

import importlib
import sys
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[4] / "examples/minimal_app"


def test_minimal_app_serves_its_documented_routes(monkeypatch, tmp_path: Path) -> None:
    from stackemic.databases import SQLite
    from stackemic.tooling.testing.helpers import LifespanTestClient as TestClient

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("stackemic.databases.SQLite", lambda _path: SQLite())
    for name in [name for name in sys.modules if name.split(".")[0] == "minimal_app"]:
        monkeypatch.delitem(sys.modules, name)
    monkeypatch.syspath_prepend(str(PROJECT / "src"))
    module = importlib.import_module("minimal_app.app")

    with TestClient(module.app) as client:
        created = client.post("/api/items", json={"name": "Widget"})
        listed = client.get("/api/items")

    assert module.api.runtime_project_ref.key == "minimal-app"
    assert module.api.project_root == PROJECT
    assert created.status_code == 201
    assert [item["name"] for item in listed.json()] == ["Widget"]


def test_minimal_app_opens_each_route_explicitly() -> None:
    """The app keeps the closed default and names each public route."""

    sources = [path.read_text(encoding="utf-8") for path in (PROJECT / "src").rglob("*.py")]
    text = "\n".join(sources)

    assert "policy_defaults" not in text
    assert "delete" not in text
    assert text.count("auth=False)\n    def ") == 2


def test_minimal_frontend_uses_the_generated_declarations() -> None:
    frontend = PROJECT / "frontend"

    assert "declare module" not in (frontend / "src/vite-env.d.ts").read_text(encoding="utf-8")
    page = (frontend / "src/main.ts").read_text(encoding="utf-8")
    assert "/api/" not in page
    assert " any" not in page
