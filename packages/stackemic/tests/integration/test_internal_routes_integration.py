from __future__ import annotations

from pathlib import Path

from stackemic import GET, BaseModel, Stack, Stackemic
from stackemic.tooling.testing.helpers import LifespanTestClient as TestClient
from stackemic.tooling.testing.helpers import testing_database_for


class HealthProbe(Stack(BaseModel)):
    __tablename__ = "health_probe"

    @GET("")
    def get(self):
        return {"ok": True}


def _stackemic_with_runtime_tools(
    runtime_tools: str | dict[str, dict[str, object]] | None = "dev",
) -> Stackemic:
    return Stackemic(
        "app",
        stacks=[HealthProbe],
        database=testing_database_for([HealthProbe]),
        project_root=Path(__file__).resolve().parents[4],
        mode="dev",
        runtime_tools=runtime_tools,
    )


def test_health_endpoint_is_public() -> None:
    app = _stackemic_with_runtime_tools()
    with TestClient(app.app) as client:
        response = client.get("/_stackemic/health")
    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "ok"
    assert payload["name"] == "app"
    assert "version" in payload


def test_ready_endpoint_reports_healthy_probe() -> None:
    app = _stackemic_with_runtime_tools(
        {"dev": {"health": True, "devtools": False, "loopback": True}}
    )
    with TestClient(app.app) as client:
        response = client.get("/_stackemic/ready")
    assert response.status_code == 200
    payload = response.json()
    assert payload.get("ok") is True
    assert payload.get("code") == "ok"
