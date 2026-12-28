from __future__ import annotations

import json
import urllib.request
from pathlib import Path

import pytest
from stackemic.adapters.fastmcp.manifests import load_mcp_manifest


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


def test_load_manifest_from_mapping_normalizes_entries() -> None:
    manifest = load_mcp_manifest(_manifest())

    assert manifest.name == "weather"
    assert [entry.name for entry in manifest.tools] == ["forecast"]
    assert [entry.name for entry in manifest.resources] == ["station"]
    assert manifest.tools[0].route_id.startswith("mcp:weather:tool:forecast:")
    assert manifest.resources[0].route_id.startswith("mcp:weather:resource:station:")


def test_route_ids_are_deterministic_for_equivalent_manifests() -> None:
    manifest_a = load_mcp_manifest(_manifest())
    manifest_b = load_mcp_manifest(
        {
            "resources": list(reversed(_manifest()["resources"])),
            "name": "weather",
            "tools": list(reversed(_manifest()["tools"])),
        }
    )

    assert {entry.name: entry.route_id for entry in manifest_a.iter_entries()} == {
        entry.name: entry.route_id for entry in manifest_b.iter_entries()
    }


def test_load_manifest_rejects_schema_less_entries() -> None:
    with pytest.raises(ValueError, match="exact input/output schemas"):
        load_mcp_manifest(
            {
                "name": "weather",
                "tools": [
                    {
                        "name": "forecast",
                        "input_schema": {"type": "object"},
                    }
                ],
            }
        )


def test_load_manifest_from_path_does_not_touch_network(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps(_manifest()), encoding="utf-8")

    def fail(*args, **kwargs):  # type: ignore[no-untyped-def]
        raise AssertionError("network access is not allowed")

    monkeypatch.setattr(urllib.request, "urlopen", fail)

    manifest = load_mcp_manifest(path)

    assert manifest.name == "weather"
    assert {entry.name for entry in manifest.iter_entries()} == {"forecast", "station"}
