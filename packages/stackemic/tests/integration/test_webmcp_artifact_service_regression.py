from __future__ import annotations

import pytest
from stackemic import GET, BaseModel, Stack, Stackemic
from stackemic.adapters.fastapi import FastAPIAdapter
from stackemic.adapters.starlette import StarletteAdapter
from stackemic.adapters.webmcp import WebMCPAdapter
from stackemic.tooling.testing.helpers import LifespanTestClient as TestClient
from stackemic.tooling.testing.helpers import testing_database_for

pytestmark = pytest.mark.integration


class SurfaceArtifactProbe(Stack(BaseModel)):
    @GET("ping")
    def ping(self) -> dict[str, bool]:
        return {"ok": True}

    @GET("hidden")
    def hidden(self) -> dict[str, bool]:
        return {"ok": True}


@pytest.mark.parametrize(
    "primary", [StarletteAdapter, FastAPIAdapter], ids=["starlette", "fastapi"]
)
@pytest.mark.parametrize("configured", [False, True], ids=["unconfigured", "configured"])
def test_webmcp_adapter_reaches_real_artifact_service_without_transport_host(
    tmp_path, monkeypatch, primary, configured
):
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(tmp_path / "cache"))
    app = Stackemic(
        "webmcp-artifact-regression",
        stacks=[SurfaceArtifactProbe],
        database=testing_database_for([SurfaceArtifactProbe]),
        project_root=tmp_path,
        adapters=[primary(), WebMCPAdapter()] if configured else [primary()],
        mode="dev",
        runtime_tools={"dev": {"devtools": True, "loopback": False, "tokens": ("artifact-token",)}},
    )

    if configured:
        app.webmcp.surface("tools", endpoints=["SurfaceArtifactProbe.ping"])

    with TestClient(app.app, base_url="http://127.0.0.1:9012") as client:
        response = client.get(
            "/_stackemic/artifacts",
            headers={"Authorization": "Bearer artifact-token"},
        )
        view_response = client.get(
            "/_stackemic/devtools/view?fresh=true",
            headers={"Authorization": "Bearer artifact-token"},
        )

    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["version"] == 3
    if not configured:
        assert "webmcp" not in payload.get("client_surfaces", {})
        return
    assert view_response.status_code == 200, view_response.text
    devtools_view = view_response.json()
    assert devtools_view["version"] == 5
    surface = payload["client_surfaces"]["webmcp"]
    assert surface["version"] == 1
    tools = surface["surfaces"]["tools"]["tools"]
    assert len(tools) == 1
    endpoint_id = tools[0]["endpoint_id"]
    assert endpoint_id in payload["endpoints"]
    assert payload["endpoints"][endpoint_id]["path"].endswith("/ping")

    document = devtools_view["adapter_documents"]["webmcp"]
    entity = next(
        item
        for item in document["entities"]
        if item["kind"] == "webmcp.tool" and item["native_contract"] == tools[0]
    )
    assert entity["route_id"] in devtools_view["route_endpoint_ids"]
    assert devtools_view["route_endpoint_ids"][entity["route_id"]] == endpoint_id
    assert entity["id"] in devtools_view["endpoints"][endpoint_id]["adapter_entity_ids"]["webmcp"]
    browser_exposures = devtools_view["endpoints"][endpoint_id]["adapter_exposure"]["webmcp"]
    assert any(
        exposure["transport"] == "browser"
        and exposure["kind"] == "tool"
        and exposure["metadata"]["documentation_entity_id"] == entity["id"]
        for exposure in browser_exposures
    )
