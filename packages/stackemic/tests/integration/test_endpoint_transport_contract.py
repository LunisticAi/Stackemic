from __future__ import annotations

from typing import Annotated, Any

import pytest
from pydantic import BaseModel as PydanticModel
from pydantic import Field
from stackemic import GET, PATCH, POST, PUT, BaseModel
from stackemic.core.stacks.stack import Stack as StackFactory
from stackemic.tooling.cli import _generate_openapi


class SearchPayload(PydanticModel):
    subjects: list[str] = Field(min_length=1)
    limit: int = Field(default=10, ge=1, le=100)


class TransportContractModel(BaseModel):
    __tablename__ = "endpoint_transport_contract"
    __route__ = "transport_contract"

    id: int

    @POST("runs/{run_id}/search")
    def search_run(
        self,
        run_id: str,
        payload: SearchPayload,
    ) -> dict[str, Any]:
        return {"run_id": run_id, "payload": payload}

    @PUT("runs/{run_id}/search")
    def replace_search(
        self,
        run_id: str,
        payload: SearchPayload,
    ) -> dict[str, Any]:
        return {"run_id": run_id, "payload": payload}

    @PATCH("runs/{run_id}/search")
    def update_search(
        self,
        run_id: str,
        payload: SearchPayload,
    ) -> dict[str, Any]:
        return {"run_id": run_id, "payload": payload}

    @PATCH("runs/{run_id}/optional")
    def update_optional(
        self,
        run_id: str,
        payload: SearchPayload | None = None,
    ) -> dict[str, Any]:
        return {"run_id": run_id, "payload": payload}

    @GET("facts")
    def facts(
        self,
        limit: Annotated[int, Field(ge=1, le=500)] = 50,
    ) -> dict[str, int]:
        return {"limit": limit}

    @GET("models/{model_id:path}")
    def model_path(self, model_id: str) -> dict[str, str]:
        return {"model_id": model_id}


def _operation(openapi: dict[str, Any], operation_id: str, method: str) -> dict[str, Any]:
    return next(
        spec[method]
        for spec in openapi["paths"].values()
        if method in spec and spec[method].get("operationId") == operation_id
    )


@pytest.mark.parametrize(
    ("operation_id", "method"),
    [
        ("TransportContractModel_search_run", "post"),
        ("TransportContractModel_replace_search", "put"),
        ("TransportContractModel_update_search", "patch"),
    ],
)
def test_body_methods_assign_each_parameter_to_one_transport_location(
    operation_id: str,
    method: str,
) -> None:
    openapi = _generate_openapi(
        StackFactory,
        [TransportContractModel],
        base_url="/api",
    )
    operation = _operation(openapi, operation_id, method)

    assert operation["parameters"] == [
        {
            "name": "run_id",
            "in": "path",
            "required": True,
            "schema": {"type": "string"},
        }
    ]
    request_body = operation["requestBody"]
    assert request_body["required"] is True
    request_schema = request_body["content"]["application/json"]["schema"]
    assert request_schema["required"] == ["payload"]
    assert set(request_schema["properties"]) == {"payload"}
    assert request_schema["properties"]["payload"]["properties"]["limit"] == {
        "default": 10,
        "maximum": 100,
        "minimum": 1,
        "type": "integer",
    }


def test_defaulted_body_parameter_does_not_require_request_body() -> None:
    openapi = _generate_openapi(
        StackFactory,
        [TransportContractModel],
        base_url="/api",
    )
    operation = _operation(
        openapi,
        "TransportContractModel_update_optional",
        "patch",
    )

    assert operation["requestBody"]["required"] is False
    payload_schema = operation["requestBody"]["content"]["application/json"]["schema"]
    assert "required" not in payload_schema
    assert payload_schema["properties"]["payload"]["default"] is None


def test_query_parameter_schema_preserves_constraints_and_default() -> None:
    openapi = _generate_openapi(
        StackFactory,
        [TransportContractModel],
        base_url="/api",
    )
    operation = _operation(openapi, "TransportContractModel_facts", "get")

    assert operation["parameters"] == [
        {
            "name": "limit",
            "in": "query",
            "required": False,
            "schema": {
                "default": 50,
                "maximum": 500,
                "minimum": 1,
                "type": "integer",
            },
        }
    ]


def test_path_converter_uses_parameter_name_in_transport_and_openapi() -> None:
    route_config = TransportContractModel.get_config()["http_methods"]["model_path"]
    assert route_config["route"] == "models/{model_id:path}"
    assert route_config["path_params"] == ["model_id"]

    openapi = _generate_openapi(
        StackFactory,
        [TransportContractModel],
        base_url="/api",
    )

    path = "/api/transport_contract/models/{model_id}"
    assert path in openapi["paths"]
    assert all(":path}" not in candidate for candidate in openapi["paths"])
    operation = openapi["paths"][path]["get"]
    assert operation["parameters"] == [
        {
            "name": "model_id",
            "in": "path",
            "required": True,
            "schema": {"type": "string"},
        }
    ]
