from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated, TypedDict

import pytest
from pydantic import Field
from stackemic import POST, BaseModel, Stack
from stackemic.tooling.testing.helpers import LifespanTestClient as TestClient

from ._entrypoints import bind_cli, bind_mcp
from ._helpers import make_public_app

_HANDLER_VALUES: list[int] = []


def _tool_data(result):
    assert result.structured_content is not None
    assert result.data is not None
    return result.structured_content


class Limits(Stack(BaseModel)):
    __tablename__ = "declarative_adapter_limits"
    __route__ = "limits"

    @POST("validate")
    def validate(
        self,
        limit: Annotated[int, Field(ge=1, le=500)] = 50,
    ) -> dict[str, int]:
        _HANDLER_VALUES.append(limit)
        return {"limit": limit}


class ParityResult(TypedDict):
    value: int
    value_type: str


class InferredParity(Stack(BaseModel)):
    __tablename__ = "inferred_projection_parity"
    __route__ = "projection-parity/inferred"

    value: int

    @POST("")
    def create(self, value) -> ParityResult:
        return {"value": value, "value_type": type(value).__name__}


class TypedParity(Stack(BaseModel)):
    __tablename__ = "typed_projection_parity"
    __route__ = "projection-parity/typed"

    value: int

    @POST("")
    def create(self, value: int) -> ParityResult:
        return {"value": value, "value_type": type(value).__name__}


@pytest.mark.integration
def test_cli_projection_enforces_annotated_constraints_before_execution() -> None:
    pytest.importorskip("stackemic.adapters.cli")
    from stackemic.adapters.cli import TyperAdapter

    _HANDLER_VALUES.clear()
    runtime = make_public_app(
        "declarative-cli-validation",
        stacks=[Limits],
        adapters=[TyperAdapter()],
        plugins=[],
    )
    bind_cli(runtime, include=("Limits.*",), access=False)
    names = runtime.cli.to_dict()["names"]
    command = next(name for name in names if name.endswith(" validate")).split()

    assert runtime.cli.main([*command, "--limit", "0"]) == 2
    assert _HANDLER_VALUES == []
    assert runtime.cli.main([*command, "--limit", "25"]) == 0
    assert _HANDLER_VALUES == [25]


@pytest.mark.integration
@pytest.mark.asyncio
async def test_typed_and_inferred_model_fields_have_identical_public_contracts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    pytest.importorskip("fastmcp")
    from stackemic.adapters.cli import TyperAdapter
    from stackemic.adapters.fastapi import FastAPIAdapter
    from stackemic.adapters.fastmcp import FastMCPAdapter
    from stackemic.adapters.swagger import SwaggerAdapter

    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.chdir(tmp_path)
    owners = ("InferredParity.*", "TypedParity.*")
    runtime = make_public_app(
        "typed-inferred-projection-parity",
        stacks=[InferredParity, TypedParity],
        mode="dev",
        runtime_tools="dev",
        project_root=Path(__file__).resolve().parents[4],
        adapters=[
            FastAPIAdapter(),
            TyperAdapter(),
            FastMCPAdapter(),
            SwaggerAdapter(),
        ],
        plugins=[],
    )
    bind_cli(runtime, include=owners, access=False)
    bind_mcp(runtime, include=owners, access=False)
    runtime.sync()

    routes = {
        route.owner: route
        for route in runtime.config.iter_routes()
        if route.method_name == "create" and route.owner in {"InferredParity", "TypedParity"}
    }
    inferred_route = routes["InferredParity"]
    typed_route = routes["TypedParity"]
    assert inferred_route.type_info.parameters == typed_route.type_info.parameters == {"value": int}
    assert inferred_route.type_info.return_type is typed_route.type_info.return_type

    expected = {"value": 7, "value_type": "int"}
    with TestClient(runtime.app, base_url="http://127.0.0.1:9012") as client:
        for path in ("/projection-parity/inferred", "/projection-parity/typed"):
            response = client.post(path, json={"value": "7"})
            assert response.status_code == 201
            assert response.json() == expected

        openapi_response = client.get("/_stackemic/swagger/openapi.json")
        assert openapi_response.status_code == 200
        openapi = openapi_response.json()
        inferred_operation = dict(openapi["paths"]["/projection-parity/inferred"]["post"])
        typed_operation = dict(openapi["paths"]["/projection-parity/typed"]["post"])
        inferred_operation.pop("operationId")
        typed_operation.pop("operationId")
        assert inferred_operation == typed_operation

        artifacts_response = client.get("/_stackemic/artifacts")
        assert artifacts_response.status_code == 200
        artifacts = artifacts_response.json()
        artifact_endpoints = {
            endpoint["path"]: endpoint
            for endpoint in artifacts["endpoints"].values()
            if endpoint["method"] == "POST"
            and endpoint["path"] in {"/projection-parity/inferred", "/projection-parity/typed"}
        }
        artifact_contract_keys = (
            "request_schema",
            "response_schema",
            "request_required",
            "path_params",
            "path_param_schemas",
            "query_params",
            "query_param_schemas",
            "success_status",
        )
        assert {
            key: artifact_endpoints["/projection-parity/inferred"][key]
            for key in artifact_contract_keys
        } == {
            key: artifact_endpoints["/projection-parity/typed"][key]
            for key in artifact_contract_keys
        }

        devtools_response = client.get("/_stackemic/devtools/view?fresh=true")
        assert devtools_response.status_code == 200
        devtools = devtools_response.json()
        devtools_endpoints = {
            endpoint["path"]: endpoint
            for endpoint in devtools["endpoints"].values()
            if endpoint["method"] == "POST"
            and endpoint["path"] in {"/projection-parity/inferred", "/projection-parity/typed"}
        }
        inferred_devtools = devtools_endpoints["/projection-parity/inferred"]
        typed_devtools = devtools_endpoints["/projection-parity/typed"]
        for key in (
            "request_schema_resolved",
            "response_schema_resolved",
        ):
            assert inferred_devtools[key] == typed_devtools[key]
        assert "validation" not in inferred_devtools
        assert "validation" not in typed_devtools
        adapter_documents = devtools["adapter_documents"]
        for output_name in ("fastapi", "cli", "fastmcp"):
            inferred_exposures = inferred_devtools["adapter_exposure"][output_name]
            typed_exposures = typed_devtools["adapter_exposure"][output_name]
            assert inferred_exposures
            assert typed_exposures
            assert len(inferred_exposures) == len(typed_exposures)

            def comparable_metadata(endpoint, exposures):
                entities_by_id = {
                    entity["id"]: entity for entity in adapter_documents[output_name]["entities"]
                }
                endpoint_entity_ids = set(endpoint["adapter_entity_ids"][output_name])
                metadata_records = []
                for exposure in exposures:
                    metadata = dict(exposure["metadata"])
                    entity_id = metadata.pop("documentation_entity_id")
                    assert entity_id in endpoint_entity_ids
                    entity = entities_by_id[entity_id]
                    assert entity["route_id"] == exposure["route_id"]
                    assert devtools["route_endpoint_ids"][entity["route_id"]] == endpoint["id"]
                    metadata_records.append(metadata)
                return metadata_records

            role_fields = ("adapter_name", "surface_name", "transport", "kind", "visible")
            assert sorted(
                tuple(exposure[field] for field in role_fields) for exposure in inferred_exposures
            ) == sorted(
                tuple(exposure[field] for field in role_fields) for exposure in typed_exposures
            )
            inferred_metadata = comparable_metadata(inferred_devtools, inferred_exposures)
            typed_metadata = comparable_metadata(typed_devtools, typed_exposures)
            if output_name == "fastapi":
                assert [metadata["type_info"] for metadata in inferred_metadata] == [
                    metadata["type_info"] for metadata in typed_metadata
                ]
            else:
                assert inferred_metadata == typed_metadata

        capsys.readouterr()
        cli_results: list[dict[str, object]] = []
        for owner in ("InferredParity", "TypedParity"):
            mapping = next(
                mapping
                for mapping in runtime.cli.mappings
                if mapping.route_spec.owner == owner and mapping.route_spec.method_name == "create"
            )
            assert runtime.cli.main([*mapping.command, "--value", "7"]) == 0
            cli_results.append(json.loads(capsys.readouterr().out))
        assert cli_results == [expected, expected]

        async with runtime.mcp.client("default") as mcp_client:
            tools = {tool.name: tool for tool in await mcp_client.list_tools()}
            inferred_tool = tools["inferredparity_create"]
            typed_tool = tools["typedparity_create"]
            assert inferred_tool.input_schema == typed_tool.input_schema
            assert inferred_tool.input_schema["properties"]["value"]["type"] == "integer"
            assert (
                _tool_data(await mcp_client.call_tool("inferredparity_create", {"value": "7"}))
                == expected
            )
            assert (
                _tool_data(await mcp_client.call_tool("typedparity_create", {"value": "7"}))
                == expected
            )


@pytest.mark.integration
@pytest.mark.asyncio
async def test_fastmcp_projection_enforces_annotated_constraints_before_execution() -> None:
    fastmcp = pytest.importorskip("fastmcp")
    from stackemic.adapters.fastmcp import FastMCPAdapter

    _HANDLER_VALUES.clear()
    runtime = make_public_app(
        "declarative-fastmcp-validation",
        stacks=[Limits],
        adapters=[FastMCPAdapter()],
        plugins=[],
    )
    bind_mcp(runtime, include=("Limits.*",), access=False)

    async with fastmcp.Client(runtime.outputs["fastmcp"].target.servers["default"]) as client:
        invalid = await client.call_tool_mcp("limits_validate", {"limit": 0})
        valid = await client.call_tool("limits_validate", {"limit": 25})

    assert invalid.is_error is True
    detail = invalid.structured_content["detail"]
    assert detail["code"] == "request_validation_failed"
    assert [(error["field"], error["code"]) for error in detail["details"]["errors"]] == [
        ("limit", "greater_than_equal")
    ]
    assert all("errors.pydantic.dev" not in getattr(item, "text", "") for item in invalid.content)
    assert _HANDLER_VALUES == [25]
    assert _tool_data(valid) == {"limit": 25}
