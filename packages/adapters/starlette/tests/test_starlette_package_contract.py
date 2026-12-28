from __future__ import annotations

from stackemic.adapters.sdk.testing import build_conformance_app
from stackemic.adapters.starlette import StarletteAdapter
from stackemic.tooling.testing.helpers import LifespanTestClient as TestClient


def test_starlette_adapter_package_exports() -> None:
    assert StarletteAdapter is not None
    assert StarletteAdapter.output_kind == "asgi"


def test_starlette_adapter_serves_conformance_route() -> None:
    app, executor, routes = build_conformance_app(StarletteAdapter())
    assert routes

    client = TestClient(app)
    response = client.get("/items/123")

    assert response.status_code == 200
    assert response.json() == {"ok": True}
    assert executor.requests[0].path_params == {"item_id": "123"}
