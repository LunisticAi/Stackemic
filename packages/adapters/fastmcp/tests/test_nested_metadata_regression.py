"""Frozen endpoint metadata must remain plain JSON at the native MCP boundary."""

from copy import deepcopy
from types import MappingProxyType

import pytest
from stackemic import POST, BaseModel, Stack, Stackemic
from stackemic.adapters.fastmcp import FastMCPAdapter
from stackemic.adapters.fastmcp.projection.options import resolve_mcp_options
from stackemic.tooling.testing import testing_database_for


def test_meta_materialization_preserves_frozen_source_and_live_options():
    leaf = MappingProxyType({"enum": ("first", "second"), "nullable": None})
    metadata = MappingProxyType({"schema": leaf, "examples": (leaf,), "empty": {}})

    def serializer(value):
        return str(value)

    def auth(context):
        return True

    definition = MappingProxyType({"meta": metadata, "serializer": serializer, "auth": auth})
    options = resolve_mcp_options(definition, surface_name="probe").roles[0].native_options
    assert options["meta"] == {
        "schema": {"enum": ["first", "second"], "nullable": None},
        "examples": [{"enum": ["first", "second"], "nullable": None}],
        "empty": {},
    }
    assert options["serializer"] is serializer
    assert options["auth"] is auth
    options["meta"]["schema"]["enum"].append("changed")
    assert metadata["schema"]["enum"] == ("first", "second")
    assert options["meta"]["examples"][0]["enum"] == ["first", "second"]
    again = resolve_mcp_options(definition, surface_name="probe").roles[0].native_options
    assert again["meta"]["schema"]["enum"] == ["first", "second"]


@pytest.mark.parametrize("metadata", [None, {}])
def test_empty_metadata_preserves_native_semantics(metadata):
    options = resolve_mcp_options({"meta": metadata}, surface_name="probe")
    assert options.roles[0].native_options["meta"] == metadata
    omitted = resolve_mcp_options({}, surface_name="probe")
    assert "meta" not in omitted.roles[0].native_options


@pytest.mark.parametrize("metadata", [[], "invalid", 1])
def test_non_mapping_metadata_is_rejected(metadata):
    with pytest.raises(TypeError, match="'meta' must be authored as a dictionary"):
        resolve_mcp_options({"meta": metadata}, surface_name="probe")


def test_component_metadata_overrides_are_copied_independently():
    shared = MappingProxyType({"items": (MappingProxyType({"value": "shared"}),)})
    prompt = MappingProxyType({"items": (MappingProxyType({"value": "prompt"}),)})
    definition = {"meta": shared, "tool": True, "prompt": {"meta": prompt}}
    roles = resolve_mcp_options(definition, surface_name="probe").roles
    tool_meta, prompt_meta = (role.native_options["meta"] for role in roles)
    assert tool_meta == {"items": [{"value": "shared"}]}
    assert prompt_meta == {"items": [{"value": "prompt"}]}
    tool_meta["items"][0]["value"] = "changed"
    assert shared["items"][0]["value"] == "shared"
    assert prompt_meta["items"][0]["value"] == "prompt"


@pytest.mark.asyncio
@pytest.mark.parametrize("authoring", ["endpoints", "extend"])
@pytest.mark.parametrize(
    ("component", "list_method"),
    [
        ({}, "list_tools"),
        ({"prompt": True}, "list_prompts"),
        ({"resource": "stackemic://metadata"}, "list_resources"),
        ({"resource": "stackemic://metadata/{value}"}, "list_resource_templates"),
    ],
)
async def test_nested_metadata_survives_discovery(tmp_path, authoring, component, list_method):
    class MetadataProbe(Stack(BaseModel)):
        @POST
        def echo(self, value: str = "first") -> str:
            return value

    metadata = {
        "input_schema": {
            "type": "object",
            "properties": {"value": {"type": "string", "enum": ["first", "second"]}},
            "required": ["value"],
        },
        "examples": [{"value": "first", "active": True, "count": 2, "optional": None}],
        "empty": {"object": {}, "array": []},
    }
    expected = deepcopy(metadata)
    definition = {**component, "meta": metadata}
    app = Stackemic(
        "metadata-regression",
        project_root=str(tmp_path),
        stacks=[MetadataProbe],
        database=testing_database_for([MetadataProbe]),
        schema_management={"mode": "bootstrap"},
        adapters=[FastMCPAdapter()],
        policy_defaults={"auth": {"enabled": False, "required": False}},
        mode="dev",
    )
    selection = (
        {"endpoints": {"MetadataProbe.echo": definition}}
        if authoring == "endpoints"
        else {"endpoints": ("MetadataProbe.echo",), "extend": {"MetadataProbe.echo": definition}}
    )
    app.fastmcp.server("probe", **selection, access="public")
    async with app.mcp.client("probe") as client:
        discover = getattr(client, list_method)
        components = await discover()
        component = next(item for item in components if (item.meta or {}).get("input_schema"))
        for key, value in expected.items():
            assert component.meta[key] == value
        component.meta["input_schema"]["required"].append("changed")
        again = await discover()
        unchanged = next(item for item in again if (item.meta or {}).get("input_schema"))
        assert unchanged.meta["input_schema"] == expected["input_schema"]
    assert metadata == expected
