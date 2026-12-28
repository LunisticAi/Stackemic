from __future__ import annotations

import json
from collections.abc import Iterator
from typing import NoReturn

import pytest
from stackemic import POST, STREAM, BaseModel, ErrorMapper, Stack, Stackemic
from stackemic.adapters.fastmcp import FastMCPAdapter
from stackemic.adapters.starlette import StarletteAdapter
from stackemic.errors import StackemicError
from stackemic.tooling.testing.helpers import LifespanTestClient as TestClient
from stackemic.tooling.testing.helpers import testing_database_for

from ._entrypoints import bind_mcp


class ForeignConflict(Exception):
    pass


class ForeignServerFailure(Exception):
    pass


class MisleadingError(Exception):
    status = 418
    code = "misleading_public_code"
    details = {"secret": "must-not-leak"}


class ErrorSurface(Stack(BaseModel)):
    @POST("mapped")
    def mapped(self) -> NoReturn:
        raise ForeignConflict("workspace changed")

    @POST("native")
    def native(self) -> NoReturn:
        raise StackemicError(
            "workspace changed",
            status=409,
            code="workspace_conflict",
            details={"retryable": True},
        )

    @POST("unhandled")
    def unhandled(self) -> NoReturn:
        raise ValueError("secret unhandled value")

    @POST("server")
    def server(self) -> NoReturn:
        raise ForeignServerFailure("secret mapped server value")

    @POST("misleading")
    def misleading(self) -> NoReturn:
        raise MisleadingError("secret arbitrary exception value")

    @STREAM
    @POST("stream")
    def stream(self) -> Iterator[str]:
        yield "before"
        raise ForeignConflict("stream changed")


def _mapper(calls: list[tuple[Exception, str]]) -> ErrorMapper:
    def map_application_error(exc, route):
        calls.append((exc, route.id))
        if isinstance(exc, ForeignConflict):
            return StackemicError(
                str(exc),
                status=409,
                code="domain_conflict",
                details={"retryable": True},
            )
        if isinstance(exc, ForeignServerFailure):
            return StackemicError(
                str(exc),
                status=503,
                code="domain_server_failure",
                details={"secret": "must-not-leak"},
            )
        return None

    return map_application_error


def _runtime(*, error_mapper: ErrorMapper | None, debug_errors: bool = False) -> Stackemic:
    bound_app = Stackemic(
        "application-error-mapper",
        stacks=[ErrorSurface],
        database=testing_database_for([ErrorSurface]),
        adapters=[StarletteAdapter(), FastMCPAdapter()],
        plugins=[],
        policy_defaults={"auth": {"enabled": False, "required": False}},
        error_mapper=error_mapper,
        debug_errors=debug_errors,
    )
    bind_mcp(bound_app, include=("ErrorSurface.*",), access=False)
    return bound_app


@pytest.mark.integration
def test_public_error_mapper_maps_foreign_error_once_and_serializes_safe_details() -> None:
    calls: list[tuple[Exception, str]] = []
    runtime = _runtime(error_mapper=_mapper(calls))

    response = TestClient(runtime.app).post("/errorsurface/mapped")

    assert response.status_code == 409
    assert response.json()["detail"] == {
        "code": "domain_conflict",
        "message": "workspace changed",
        "http_method": "POST",
        "route": "/errorsurface/mapped",
        "method": "mapped",
        "details": {"retryable": True},
    }
    assert len(calls) == 1
    assert isinstance(calls[0][0], ForeignConflict)


@pytest.mark.integration
def test_native_stackemic_error_bypasses_mapper() -> None:
    calls: list[tuple[Exception, str]] = []
    runtime = _runtime(error_mapper=_mapper(calls))

    response = TestClient(runtime.app).post("/errorsurface/native")

    assert response.status_code == 409
    assert response.json()["detail"] == {
        "code": "workspace_conflict",
        "message": "workspace changed",
        "http_method": "POST",
        "route": "/errorsurface/native",
        "method": "native",
        "details": {"retryable": True},
    }
    assert calls == []


@pytest.mark.integration
@pytest.mark.asyncio
async def test_direct_stackemic_error_has_transport_parity_without_mapper() -> None:
    fastmcp = pytest.importorskip("fastmcp")
    calls: list[tuple[Exception, str]] = []
    runtime = _runtime(error_mapper=_mapper(calls))

    http_response = TestClient(runtime.app).post("/errorsurface/native")
    async with fastmcp.Client(runtime.outputs["fastmcp"].target.servers["default"]) as client:
        mcp_result = await client.call_tool_mcp("errorsurface_native", {})

    assert http_response.status_code == 409
    assert mcp_result.is_error is True
    assert mcp_result.structured_content == http_response.json()
    assert mcp_result.meta["stackemic"]["status"] == 409
    assert calls == []


@pytest.mark.integration
def test_mapper_none_uses_normal_redacted_internal_error() -> None:
    calls: list[tuple[Exception, str]] = []
    runtime = _runtime(error_mapper=_mapper(calls))

    response = TestClient(runtime.app).post("/errorsurface/unhandled")

    assert response.status_code == 500
    assert response.json()["detail"]["code"] == "internal_error"
    assert response.json()["detail"]["message"] == "Internal server error"
    assert "secret unhandled value" not in response.text
    assert len(calls) == 1


@pytest.mark.integration
def test_mapped_server_error_is_redacted_in_production() -> None:
    runtime = _runtime(error_mapper=_mapper([]))

    response = TestClient(runtime.app).post("/errorsurface/server")

    assert response.status_code == 503
    assert response.json()["detail"]["code"] == "internal_error"
    assert response.json()["detail"]["message"] == "Internal server error"
    assert "domain_server_failure" not in response.text
    assert "must-not-leak" not in response.text


@pytest.mark.integration
@pytest.mark.parametrize("invalid_result", ["invalid", (409, {"detail": {}})])
def test_invalid_mapper_result_is_redacted_and_reported_as_mapper_failure(invalid_result) -> None:
    runtime = _runtime(error_mapper=lambda exc, route: invalid_result)

    response = TestClient(runtime.app).post("/errorsurface/mapped")

    assert response.status_code == 500
    assert response.json()["detail"]["code"] == "error_mapper_failed"
    assert response.json()["detail"]["message"] == "Internal server error"


@pytest.mark.integration
def test_mapper_exception_is_redacted() -> None:
    def broken_mapper(exc, route):
        raise RuntimeError("secret mapper failure")

    runtime = _runtime(error_mapper=broken_mapper)

    response = TestClient(runtime.app).post("/errorsurface/mapped")

    assert response.status_code == 500
    assert response.json()["detail"]["code"] == "error_mapper_failed"
    assert response.json()["detail"]["message"] == "Internal server error"
    assert "secret mapper failure" not in response.text


@pytest.mark.integration
def test_unhandled_exception_attributes_are_never_inferred() -> None:
    runtime = _runtime(error_mapper=_mapper([]))

    response = TestClient(runtime.app).post("/errorsurface/misleading")

    assert response.status_code == 500
    assert response.json()["detail"]["code"] == "internal_error"
    assert response.json()["detail"]["message"] == "Internal server error"
    assert "misleading_public_code" not in response.text
    assert "must-not-leak" not in response.text


@pytest.mark.integration
def test_mapper_applies_to_streaming_errors() -> None:
    calls: list[tuple[Exception, str]] = []
    runtime = _runtime(error_mapper=_mapper(calls))

    with TestClient(runtime.app).stream("POST", "/errorsurface/stream") as response:
        body = "".join(response.iter_text())

    assert response.status_code == 200
    assert "data: before" in body
    error_frame = body.split("event: error\ndata: ", 1)[1].strip()
    payload = json.loads(error_frame)
    assert payload["detail"]["code"] == "domain_conflict"
    assert payload["detail"]["message"] == "stream changed"
    assert payload["detail"]["details"] == {"retryable": True}
    assert len(calls) == 1


@pytest.mark.integration
def test_mapper_failure_in_stream_is_redacted() -> None:
    def broken_mapper(exc, route):
        raise RuntimeError("secret streaming mapper failure")

    runtime = _runtime(error_mapper=broken_mapper)

    with TestClient(runtime.app).stream("POST", "/errorsurface/stream") as response:
        body = "".join(response.iter_text())

    error_frame = body.split("event: error\ndata: ", 1)[1].strip()
    payload = json.loads(error_frame)
    assert payload["detail"]["code"] == "error_mapper_failed"
    assert payload["detail"]["message"] == "Internal server error"
    assert "secret streaming mapper failure" not in body


@pytest.mark.integration
@pytest.mark.asyncio
async def test_http_and_fastmcp_share_error_mapping() -> None:
    fastmcp = pytest.importorskip("fastmcp")
    calls: list[tuple[Exception, str]] = []
    runtime = _runtime(error_mapper=_mapper(calls))

    http_response = TestClient(runtime.app).post("/errorsurface/mapped")
    async with fastmcp.Client(runtime.outputs["fastmcp"].target.servers["default"]) as client:
        mcp_result = await client.call_tool_mcp("errorsurface_mapped", {})

    assert http_response.status_code == 409
    assert mcp_result.is_error is True
    assert mcp_result.structured_content == http_response.json()
    assert mcp_result.meta["stackemic"]["status"] == 409
    assert len(calls) == 2


@pytest.mark.integration
def test_error_mapper_registration_does_not_change_route_metadata() -> None:
    without_mapper = _runtime(error_mapper=None)
    with_mapper = _runtime(error_mapper=_mapper([]))

    assert [route.to_dict() for route in with_mapper.config.routes] == [
        route.to_dict() for route in without_mapper.config.routes
    ]
