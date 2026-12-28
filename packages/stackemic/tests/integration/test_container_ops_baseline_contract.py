from __future__ import annotations

import importlib
import sys
from pathlib import Path

from stackemic.tooling.migrations import upgrade_application_database
from stackemic.tooling.testing.helpers import LifespanTestClient as TestClient


def _load_production_module(monkeypatch, tmp_path: Path):
    root = Path(__file__).resolve().parents[4]
    project_root = root / "examples/production_baseline"
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "dont_write_bytecode", True)
    database = tmp_path / "production.db"
    monkeypatch.setenv(
        "STACKEMIC_PRODUCTION_BASELINE_DATABASE",
        str(database),
    )
    monkeypatch.setenv("STACKEMIC_PRODUCTION_BASELINE_DISABLE_OBSERVABILITY", "1")
    # The application reads its environment at import, so each test imports it again.
    for name in [name for name in sys.modules if name.split(".")[0] == "production_baseline"]:
        monkeypatch.delitem(sys.modules, name)
    monkeypatch.syspath_prepend(str(project_root / "src"))
    module = importlib.import_module("production_baseline.app")
    receipt = upgrade_application_database(module.api)
    assert receipt["outcome"] == "applied"
    assert module.api.name == "production-baseline"
    assert module.api.project_key == "production-baseline"
    assert module.api.project_root == project_root
    assert module.api.database_url == f"sqlite:///{database}"
    assert not (project_root / "production.db").exists()
    return module


def _route_for(module, method_name: str) -> str:
    for route in module.api.config.routes:
        route_owner = getattr(route, "owner", None)
        route_method = getattr(route, "method_name", None)
        route_path = getattr(route, "path", None)
        if route_owner == "Item" and route_method == method_name:
            assert isinstance(route_path, str)
            return route_path
        if isinstance(route, dict):
            if route.get("route_owner") == "Item" and route.get("route_method") == method_name:
                route_path = route.get("route")
                assert isinstance(route_path, str)
                return route_path
    raise AssertionError(f"Could not resolve route for method '{method_name}'")


def test_production_baseline_exposes_health_and_readiness_contract(
    monkeypatch, tmp_path: Path
) -> None:
    module = _load_production_module(monkeypatch, tmp_path)
    app = module.app

    with TestClient(app) as client:
        health = client.get("/_stackemic/health")
        assert health.status_code == 200
        assert isinstance(health.json(), dict)

        readiness = client.get("/_stackemic/ready")
        assert readiness.status_code in {200, 503}
        payload = readiness.json()
        assert isinstance(payload, dict)
        assert "ok" in payload
        assert "checked_at" in payload


def test_production_baseline_requires_the_service_token_for_item_routes(
    monkeypatch, tmp_path: Path
) -> None:
    token = "container-smoke-token"
    monkeypatch.setenv("STACKEMIC_CONTAINER_SMOKE_TOKEN", token)
    module = _load_production_module(monkeypatch, tmp_path)
    app = module.app
    assert module.api.runtime_tools.tokens == (token,)
    list_route = _route_for(module, "get")
    create_route = _route_for(module, "post")
    remove_route = _route_for(module, "remove")

    with TestClient(app) as client:
        response = client.get(list_route)
        assert response.status_code == 403

        response = client.post(
            create_route,
            json={"name": "smoke"},
            headers={"authorization": "Bearer container-smoke-token"},
        )
        assert response.status_code == 201
        assert response.json()["name"] == "smoke"
        assert response.json()["created_at"] is not None
        assert response.json()["updated_at"] is not None

        response = client.get(
            list_route,
            headers={"authorization": "Bearer container-smoke-token"},
        )
        assert response.status_code == 200
        assert isinstance(response.json()[0]["id"], int)
        assert response.json()[0]["created_at"] is not None
        assert response.json()[0]["updated_at"] is not None

        item_id = response.json()[0]["id"]
        remove_url = remove_route.replace("{id}", str(item_id))
        assert client.delete(remove_url).status_code == 403
        response = client.delete(
            remove_url,
            headers={"authorization": "Bearer container-smoke-token"},
        )
        assert response.status_code == 200
        assert response.json() == {"id": item_id}
