from __future__ import annotations

from pathlib import Path

from stackemic import BaseModel, Stack, Stackemic
from stackemic.tooling.testing.helpers import LifespanTestClient as TestClient
from stackemic.tooling.testing.helpers import testing_database_for


class Item(Stack(BaseModel)):
    pass


def _app(
    *,
    mode: str = "auto",
    runtime_tools: str | dict[str, dict[str, object]] | None = None,
) -> Stackemic:
    return Stackemic(
        "runtime-devtools-exposure",
        stacks=[Item],
        database=testing_database_for([Item]),
        project_root=Path.cwd().resolve(),
        runtime_origin="http://127.0.0.1:8000",
        mode=mode,
        runtime_tools=runtime_tools,
    )


def test_auto_without_environment_hides_runtime_tools(monkeypatch) -> None:
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    monkeypatch.delenv("STACKEMIC_MODE", raising=False)
    monkeypatch.delenv("STACKEMIC_ENV", raising=False)
    monkeypatch.delenv("APP_ENV", raising=False)
    monkeypatch.delenv("ENV", raising=False)
    app = _app()
    with TestClient(app.app) as client:
        health = client.get("/_stackemic/health")
        runtime = client.get("/_stackemic/artifacts")
    assert app.mode == "prod"
    assert health.status_code == 404
    assert runtime.status_code == 404


def test_explicit_dev_exposes_health_and_runtime_artifacts_over_loopback() -> None:
    app = _app(mode="dev")
    with TestClient(app.app) as client:
        health = client.get("/_stackemic/health")
        runtime = client.get("/_stackemic/artifacts")
    assert app.mode == "dev"
    assert health.status_code == 200
    assert runtime.status_code == 200


def test_ci_auto_resolves_prod_and_hides_devtools(monkeypatch) -> None:
    monkeypatch.setenv("CI", "1")
    app = _app()
    with TestClient(app.app) as client:
        health = client.get("/_stackemic/health")
        runtime = client.get("/_stackemic/runtime")
    assert app.mode == "prod"
    assert health.status_code == 404
    assert runtime.status_code == 404


def test_explicit_prod_mode_hides_devtools() -> None:
    app = _app(mode="prod")
    with TestClient(app.app) as client:
        health = client.get("/_stackemic/health")
        runtime = client.get("/_stackemic/runtime")
    assert health.status_code == 404
    assert runtime.status_code == 404


def test_prod_mode_custom_runtime_tools_exposes_health_only() -> None:
    app = _app(
        mode="prod",
        runtime_tools={"prod": {"health": True, "loopback": True}},
    )
    with TestClient(app.app) as client:
        health = client.get("/_stackemic/health")
        runtime = client.get("/_stackemic/runtime")
    assert health.status_code == 200
    assert runtime.status_code == 404


def test_dev_mode_custom_runtime_tools_rejects_loopback_without_token() -> None:
    app = _app(
        mode="dev",
        runtime_tools={"dev": {"devtools": True, "health": True, "loopback": False}},
    )
    with TestClient(app.app) as client:
        response = client.get("/_stackemic/runtime")
    assert response.status_code == 403
