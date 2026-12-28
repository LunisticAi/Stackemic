from __future__ import annotations

import anyio
from stackemic import GET, BaseModel, Stack
from stackemic.databases import SQLite
from stackemic.tooling.testing.helpers import LifespanTestClient as TestClient

from ._helpers import make_public_app


class RequestTimeoutProbe(Stack(BaseModel)):
    @GET("slow")
    async def slow(self):
        await anyio.sleep(0.05)
        return {"ok": True}


def test_http_request_timeout_returns_deterministic_error_contract() -> None:
    app = make_public_app(
        "request-timeout-http",
        stacks=[RequestTimeoutProbe],
        request_timeout_seconds=0.01,
        database=SQLite(busy_timeout_seconds=0.005),
    )
    route_path = next(route.path for route in app.config.routes if route.method_name == "slow")

    with TestClient(app.app) as client:
        response = client.get(route_path)

    assert response.status_code == 503
    body = response.json()
    assert body["detail"]["code"] == "request_timeout"
    assert body["detail"]["http_method"] == "GET"
    assert body["detail"]["route"] == route_path
    assert body["detail"]["method"] == "slow"
