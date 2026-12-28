from __future__ import annotations

from types import SimpleNamespace
from typing import Any, AsyncIterator

import pytest
from pydantic import BaseModel as PydanticModel
from pydantic import ConfigDict, Field
from stackemic import GET, POST, BaseModel, Stack, Stackemic
from stackemic.adapters.starlette import StarletteAdapter
from stackemic.errors import StackemicError
from stackemic.tooling.testing.helpers import LifespanTestClient as TestClient
from stackemic.tooling.testing.helpers import testing_database_for

TOKEN = "http-input-order-token"


class ReadInput(PydanticModel):
    model_config = ConfigDict(extra="forbid")

    path: str
    token_budget: int = Field(default=2000, ge=1)


class HttpInputOrderProbe(Stack(BaseModel)):
    __tablename__ = "http_input_order_probe"

    @POST("read", auth=True)
    async def read(self, body: ReadInput) -> dict[str, Any]:
        return {"path": body.path}

    @GET("search", auth=True)
    async def search(self, limit: int) -> dict[str, int]:
        return {"limit": limit}

    @GET("stream", auth=True)
    async def stream(self, limit: int) -> AsyncIterator[dict[str, int]]:
        yield {"limit": limit}

    @POST("open", auth=False)
    async def open(self, body: ReadInput) -> dict[str, Any]:
        return {"path": body.path}


def _client(checks: list[str]) -> TestClient:
    def authenticate(route, request, _config):
        checks.append(route.method_name)
        if request.headers.get("authorization") != f"Bearer {TOKEN}":
            raise StackemicError(
                "A bearer token is required", status=401, code="authentication_required"
            )
        request.state.user = SimpleNamespace(id="http-reader")

    app = Stackemic(
        "http-input-order",
        stacks=[HttpInputOrderProbe],
        database=testing_database_for([HttpInputOrderProbe]),
        adapters=[StarletteAdapter()],
        plugins=[],
        auth_policy=authenticate,
        policy_defaults={"auth": {"enabled": True, "required": True}},
    )
    return TestClient(app.app)


INVALID_REQUESTS = [
    pytest.param(
        "post",
        "/http_input_order_probe/read",
        {"json": {"body": {"path": "a.py", "token_budget": 0}}},
        id="body-constraint",
    ),
    pytest.param("post", "/http_input_order_probe/read", {"json": {}}, id="body-missing"),
    pytest.param(
        "get", "/http_input_order_probe/search", {"params": {"limit": "many"}}, id="query-type"
    ),
    pytest.param(
        "get",
        "/http_input_order_probe/stream",
        {"params": {"limit": "many"}},
        id="stream-query-type",
    ),
    pytest.param(
        "post",
        "/http_input_order_probe/read",
        {"params": {"body": "a.py"}, "json": {"body": {"path": "a.py"}}},
        id="body-field-in-query",
    ),
]


@pytest.mark.parametrize(("method", "path", "options"), INVALID_REQUESTS)
def test_unauthenticated_invalid_request_reports_authentication_first(
    method, path, options
) -> None:
    checks: list[str] = []
    with _client(checks) as client:
        response = getattr(client, method)(path, **options)

    assert response.status_code == 401
    detail = response.json()["detail"]
    assert detail["code"] == "authentication_required"
    assert "details" not in detail
    assert len(checks) == 1


@pytest.mark.parametrize(("method", "path", "options"), INVALID_REQUESTS)
def test_authenticated_invalid_request_reports_field_errors(method, path, options) -> None:
    checks: list[str] = []
    with _client(checks) as client:
        response = getattr(client, method)(
            path, headers={"authorization": f"Bearer {TOKEN}"}, **options
        )

    assert response.status_code == 422
    detail = response.json()["detail"]
    assert detail["code"] in {
        "request_validation_failed",
        "missing_required_parameters",
        "ambiguous_request_inputs",
        "request_transport_mismatch",
    }
    assert detail["details"]["errors"]
    assert len(checks) == 1


def test_public_invalid_request_reports_field_errors() -> None:
    with _client([]) as client:
        response = client.post(
            "/http_input_order_probe/open", json={"body": {"path": "a.py", "token_budget": 0}}
        )

    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "request_validation_failed"
