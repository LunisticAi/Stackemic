from __future__ import annotations

import pytest
from stackemic import GET, BaseModel, Stack, Stackemic
from stackemic.adapters.fastapi import FastAPIAdapter
from stackemic.adapters.starlette import StarletteAdapter
from stackemic.adapters.swagger import SwaggerAdapter
from stackemic.tooling.testing.helpers import LifespanTestClient as TestClient
from stackemic.tooling.testing.helpers import testing_database_for


class Widget(BaseModel):
    __tablename__ = "swagger_widget_outputs"
    id: int

    @GET("")
    def list(self):
        return [{"name": "item"}]


@pytest.mark.parametrize("primary", ["starlette", "fastapi"])
def test_swagger_adapter_output_mounts_with_supported_primary(
    primary, tmp_path, monkeypatch
) -> None:
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(tmp_path / "cache"))
    if primary == "starlette":
        primary_adapter = StarletteAdapter()
    else:
        primary_adapter = FastAPIAdapter()

    runtime = Stackemic(
        "swagger-output",
        stacks=[Stack(Widget)],
        adapters=[primary_adapter, SwaggerAdapter()],
        database=testing_database_for([Widget]),
        runtime_tools="dev",
        policy_defaults={"auth": {"enabled": False}},
    )

    primary_name = primary
    assert runtime.outputs[primary_name].kind == "asgi"
    assert runtime.outputs["swagger"].kind == "mount"
    assert runtime.outputs["swagger"].is_primary is False
    assert any(mount.path == "/_stackemic/swagger" for mount in runtime.outputs["swagger"].mounts)
    assert (
        runtime.adapter_contexts["swagger"].executor
        is runtime.adapter_contexts[primary_name].executor
    )

    runtime.sync()

    with TestClient(runtime.app, base_url="http://127.0.0.1:9013") as client:
        response = client.get("/_stackemic/swagger/")
        assert response.status_code == 200
        assert "./assets/swagger-ui-bundle.js" in response.text

        response = client.get("/_stackemic/swagger/openapi.json")
        payload = response.json()
        assert response.status_code == 200
        assert "openapi" in payload
        assert "paths" in payload
        assert "/swagger_widget_outputs" in payload["paths"]

        devtools_view = client.get("/_stackemic/devtools/view")
        assert devtools_view.status_code == 200


def test_swagger_adapter_output_absent_without_adapter(tmp_path, monkeypatch) -> None:
    runtime = Stackemic(
        "no-swagger-output",
        stacks=[Stack(Widget)],
        adapters=[StarletteAdapter()],
        database=testing_database_for([Widget]),
        runtime_tools="dev",
        policy_defaults={"auth": {"enabled": False}},
    )

    assert "swagger" not in runtime.outputs

    client = TestClient(runtime.app)
    response = client.get("/_stackemic/swagger/")
    assert response.status_code == 404
