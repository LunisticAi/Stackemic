from __future__ import annotations

import json
import urllib.request
from pathlib import Path

import pytest
from stackemic.adapters.fastmcp.plugins import MCPIngestPlugin


def _manifest() -> dict[str, object]:
    return {
        "name": "weather",
        "tools": [
            {
                "name": "forecast",
                "description": "Get the forecast",
                "input_schema": {
                    "type": "object",
                    "properties": {"city": {"type": "string"}},
                    "required": ["city"],
                },
                "output_schema": {
                    "type": "object",
                    "properties": {"summary": {"type": "string"}},
                    "required": ["summary"],
                },
            }
        ],
        "resources": [
            {
                "name": "station",
                "uri": "mcp://weather/station",
                "input_schema": {
                    "type": "object",
                    "properties": {"station_id": {"type": "string"}},
                    "required": ["station_id"],
                },
                "output_schema": {
                    "type": "object",
                    "properties": {"name": {"type": "string"}},
                    "required": ["name"],
                },
            }
        ],
    }


def test_ingest_plugin_builds_route_specs() -> None:
    plugin = MCPIngestPlugin(manifest=_manifest())
    routes = {route.method_name: route for route in plugin.route_specs()}

    assert routes["forecast"].http_method == "POST"
    assert routes["forecast"].doc["input_schema"]["required"] == ["city"]
    assert routes["forecast"].doc["output_schema"]["required"] == ["summary"]
    assert routes["station"].http_method == "GET"
    assert routes["station"].doc["uri"] == "mcp://weather/station"
    assert routes["forecast"].owner == "weather"


def test_ingest_plugin_refuses_schema_less_manifest() -> None:
    plugin = MCPIngestPlugin(
        manifest={
            "name": "weather",
            "tools": [
                {
                    "name": "forecast",
                    "input_schema": {"type": "object"},
                }
            ],
        }
    )

    with pytest.raises(ValueError, match="exact input/output schemas"):
        plugin.route_specs()


def test_ingest_plugin_route_ids_are_deterministic() -> None:
    plugin_a = MCPIngestPlugin(manifest=_manifest())
    plugin_b = MCPIngestPlugin(
        manifest={
            "name": "weather",
            "resources": list(reversed(_manifest()["resources"])),
            "tools": list(reversed(_manifest()["tools"])),
        }
    )

    assert {route.method_name: route.id for route in plugin_a.route_specs()} == {
        route.method_name: route.id for route in plugin_b.route_specs()
    }


def test_ingest_plugin_loads_path_without_network(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps(_manifest()), encoding="utf-8")

    def fail(*args, **kwargs):  # type: ignore[no-untyped-def]
        raise AssertionError("network access is not allowed")

    monkeypatch.setattr(urllib.request, "urlopen", fail)

    plugin = MCPIngestPlugin(manifest_path=path)

    assert {route.method_name for route in plugin.route_specs()} == {"forecast", "station"}
