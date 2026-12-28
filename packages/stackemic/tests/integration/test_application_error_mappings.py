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


class DomainError(Exception):
    def __init__(
        self,
        message: str,
        *,
        code: str,
        details: dict[str, object] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.details = details or {}


class ConfigurationError(DomainError):
    pass


class SpecificConfigurationError(ConfigurationError):
    pass


class ServerError(DomainError):
    pass


class UnregisteredError(Exception):
    code = "must_not_leak"
    details = {"secret": True}


class DeclarativeErrorSurface(Stack(BaseModel)):
    @POST("configuration")
    def configuration(self) -> NoReturn:
        raise SpecificConfigurationError(
            "configuration is invalid",
            code="invalid_configuration",
            details={"field": "source"},
        )

    @POST("native")
    def native(self) -> NoReturn:
        raise StackemicError("native conflict", status=409, code="native_conflict")

    @POST("unregistered")
    def unregistered(self) -> NoReturn:
        raise UnregisteredError("secret value")

    @POST("malformed")
    def malformed(self) -> NoReturn:
        error = ConfigurationError(
            "must not be exposed",
            code="malformed_configuration",
        )
        error.details = ["not", "a", "mapping"]
        raise error

    @POST("server")
    def server(self) -> NoReturn:
        raise ServerError(
            "secret upstream failure",
            code="upstream_failure",
            details={"secret": True},
        )

    @STREAM
    @POST("stream")
    def stream(self) -> Iterator[str]:
        yield "before"
        raise ConfigurationError(
            "stream configuration is invalid",
            code="invalid_stream_configuration",
            details={"field": "stream"},
        )


def _runtime(
    *,
    error_mapper: ErrorMapper | None = None,
    debug_errors: bool = False,
) -> Stackemic:
    bound_app = Stackemic(
        "application-error-mappings",
        stacks=[DeclarativeErrorSurface],
        database=testing_database_for([DeclarativeErrorSurface]),
        adapters=[StarletteAdapter(), FastMCPAdapter()],
        plugins=[],
        policy_defaults={"auth": {"enabled": False, "required": False}},
        error_mappings={
            DomainError: {"status": 400},
            ConfigurationError: {"status": 422},
            ServerError: {"status": 503},
        },
        error_mapper=error_mapper,
        debug_errors=debug_errors,
    )
    bind_mcp(bound_app, include=("DeclarativeErrorSurface.*",), access=False)
    return bound_app


@pytest.mark.integration
def test_declarative_mapping_uses_most_specific_registered_class() -> None:
    runtime = _runtime()

    response = TestClient(runtime.app).post("/declarativeerrorsurface/configuration")

    assert response.status_code == 422
    assert response.json()["detail"] == {
        "code": "invalid_configuration",
        "message": "configuration is invalid",
        "http_method": "POST",
        "route": "/declarativeerrorsurface/configuration",
        "method": "configuration",
        "details": {"field": "source"},
    }


@pytest.mark.integration
def test_declarative_mapping_wins_and_native_error_bypasses_both_surfaces() -> None:
    calls: list[Exception] = []

    def mapper(exc, route):
        calls.append(exc)
        return StackemicError("callable result", status=418, code="callable_result")

    runtime = _runtime(error_mapper=mapper)
    client = TestClient(runtime.app)

    declarative = client.post("/declarativeerrorsurface/configuration")
    native = client.post("/declarativeerrorsurface/native")

    assert declarative.status_code == 422
    assert declarative.json()["detail"]["code"] == "invalid_configuration"
    assert native.status_code == 409
    assert native.json()["detail"]["code"] == "native_conflict"
    assert calls == []


@pytest.mark.integration
def test_unregistered_exception_reaches_callable_or_redacted_fallback() -> None:
    calls: list[Exception] = []

    def mapper(exc, route):
        calls.append(exc)
        return None

    runtime = _runtime(error_mapper=mapper)

    response = TestClient(runtime.app).post("/declarativeerrorsurface/unregistered")

    assert response.status_code == 500
    assert response.json()["detail"]["code"] == "internal_error"
    assert response.json()["detail"]["message"] == "Internal server error"
    assert "must_not_leak" not in response.text
    assert "secret value" not in response.text
    assert len(calls) == 1


@pytest.mark.integration
def test_invalid_registered_error_contract_fails_closed_without_callable_fallback() -> None:
    calls: list[Exception] = []

    def mapper(exc, route):
        calls.append(exc)
        return StackemicError("must not run", status=418, code="callable_result")

    runtime = _runtime(error_mapper=mapper)

    response = TestClient(runtime.app).post("/declarativeerrorsurface/malformed")

    assert response.status_code == 500
    assert response.json()["detail"]["code"] == "error_mapping_failed"
    assert response.json()["detail"]["message"] == "Internal server error"
    assert "must not be exposed" not in response.text
    assert "malformed_configuration" not in response.text
    assert calls == []


@pytest.mark.integration
def test_declaratively_mapped_server_error_is_redacted() -> None:
    runtime = _runtime()

    response = TestClient(runtime.app).post("/declarativeerrorsurface/server")

    assert response.status_code == 503
    assert response.json()["detail"]["code"] == "internal_error"
    assert response.json()["detail"]["message"] == "Internal server error"
    assert "upstream_failure" not in response.text
    assert "secret upstream failure" not in response.text


@pytest.mark.integration
def test_declarative_mapping_applies_to_streaming_errors() -> None:
    runtime = _runtime()

    with TestClient(runtime.app).stream("POST", "/declarativeerrorsurface/stream") as response:
        body = "".join(response.iter_text())

    error_frame = body.split("event: error\ndata: ", 1)[1].strip()
    payload = json.loads(error_frame)
    assert payload["detail"]["code"] == "invalid_stream_configuration"
    assert payload["detail"]["message"] == "stream configuration is invalid"
    assert payload["detail"]["details"] == {"field": "stream"}


@pytest.mark.integration
@pytest.mark.asyncio
async def test_http_and_fastmcp_share_declarative_mapping() -> None:
    fastmcp = pytest.importorskip("fastmcp")
    runtime = _runtime()

    http_response = TestClient(runtime.app).post("/declarativeerrorsurface/configuration")
    async with fastmcp.Client(runtime.outputs["fastmcp"].target.servers["default"]) as client:
        mcp_result = await client.call_tool_mcp(
            "declarativeerrorsurface_configuration",
            {},
        )

    assert http_response.status_code == 422
    assert mcp_result.isError is True
    assert mcp_result.structuredContent == http_response.json()
    assert mcp_result.meta["stackemic"]["status"] == 422


@pytest.mark.integration
def test_error_mappings_do_not_change_route_metadata() -> None:
    with_mappings = _runtime()
    without_mappings = Stackemic(
        "application-without-error-mappings",
        stacks=[DeclarativeErrorSurface],
        database=testing_database_for([DeclarativeErrorSurface]),
        policy_defaults={"auth": {"enabled": False, "required": False}},
    )

    assert [route.to_dict() for route in with_mappings.config.routes] == [
        route.to_dict() for route in without_mappings.config.routes
    ]
