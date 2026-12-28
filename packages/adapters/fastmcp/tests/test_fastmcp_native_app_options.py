"""Nested native options of a managed tool reach the tool list as plain containers."""

from __future__ import annotations

from typing import Any

import pytest
from fastmcp import Client
from stackemic import GET, BaseModel, Stack, Stackemic
from stackemic.adapters.fastmcp import FastMCPAdapter
from stackemic.tooling.testing.helpers import testing_database_for


class AppCard(Stack(BaseModel)):
    __tablename__ = "fastmcp_app_option_cards"

    @GET("show", auth=False)
    async def show(self) -> dict[str, Any]:
        return {"city": "Lyon"}


_SCHEMA = {
    "type": "object",
    "properties": {"city": {"type": "string", "enum": ["Lyon", "Paris"]}},
    "required": ["city"],
}


@pytest.mark.asyncio
@pytest.mark.parametrize("runtime_tools", ["dev", "prod"])
@pytest.mark.parametrize(
    "options",
    [
        {"app": {"resourceUri": "ui://card.html"}},
        {"resource": "cards://show", "tool": {"app": {"resourceUri": "ui://card.html"}}},
        {
            "app": {
                "resourceUri": "ui://card.html",
                "csp": {"connectDomains": ["https://a.example"]},
            }
        },
        {"output_schema": _SCHEMA},
        {"annotations": {"title": "Show"}, "icons": [{"src": "https://a.example/i.png"}]},
    ],
    ids=["app", "tool-app", "nested-app", "output-schema", "annotations-and-icons"],
)
async def test_a_managed_tool_lists_its_nested_native_options(
    options: dict[str, Any], runtime_tools: Any
) -> None:
    app = Stackemic(
        "app-options",
        stacks=[AppCard],
        database=testing_database_for([AppCard]),
        adapters=[FastMCPAdapter()],
        runtime_tools=runtime_tools,
    )
    server = app.fastmcp.server(
        "cards", endpoints=[{"AppCard.show": {"name": "show", **options}}], access="public"
    )

    async with Client(server) as client:
        (tool,) = await client.list_tools()
        result = await client.call_tool("show", {})

    wire = tool.model_dump(mode="json", by_alias=True, exclude_none=True)
    app_option = options.get("app") or options.get("tool", {}).get("app")
    if app_option is not None:
        assert wire["_meta"]["ui"] == app_option
    if "output_schema" in options:
        # A large result can become a snapshot, which adds its own alternative.
        assert _SCHEMA in wire["outputSchema"]["anyOf"]
    if "icons" in options:
        assert wire["icons"] == options["icons"]
        assert wire["annotations"]["title"] == "Show"
    assert result.structured_content == {"city": "Lyon"}
