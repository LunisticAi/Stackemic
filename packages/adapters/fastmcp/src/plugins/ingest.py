"""FastMCP ingest plugin."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping

from stackemic.core.contracts.config import RouteOptions, RouteSpec, TypeInfo
from stackemic.plugins.sdk import ConfiguredPlugin, PluginContext, PluginContribution

from ..manifests import MCPManifest, load_mcp_manifest


class MCPIngestPlugin(ConfiguredPlugin, name="mcp_ingest"):
    manifest_path: str | Path | None = None
    manifest: Mapping[str, Any] | None = None

    def validate_options(self) -> None:
        if (self.manifest_path is None) == (self.manifest is None):
            raise ValueError(
                "MCPIngestPlugin requires exactly one of `manifest_path` or `manifest`."
            )

    def _manifest(self) -> MCPManifest:
        if self.manifest is not None:
            return load_mcp_manifest(self.manifest)
        return load_mcp_manifest(self.manifest_path)

    def route_specs(self) -> tuple[RouteSpec, ...]:
        manifest = self._manifest()
        routes: list[RouteSpec] = []

        for entry in manifest.iter_entries():
            http_method = "POST" if entry.kind == "tool" else "GET"
            route = RouteSpec(
                id=entry.route_id,
                owner=manifest.name,
                path=f"/mcp/{entry.kind}s/{entry.name}",
                http_method=http_method,
                method_name=entry.name,
                type_info=TypeInfo(
                    parameters={"input_schema": dict(entry.input_schema)},
                    return_type=dict(entry.output_schema),
                ),
                options=RouteOptions(
                    strict_query=False,
                    strict_body=False,
                    policies={
                        "mcp": {
                            "kind": entry.kind,
                            "manifest": manifest.name,
                            "input_schema": dict(entry.input_schema),
                            "output_schema": dict(entry.output_schema),
                        }
                    },
                ),
                doc={
                    "kind": entry.kind,
                    "name": entry.name,
                    "description": entry.description,
                    "uri": entry.uri,
                    "input_schema": dict(entry.input_schema),
                    "output_schema": dict(entry.output_schema),
                    "route_id": entry.route_id,
                },
                stack_name=manifest.name,
            )
            routes.append(route)

        return tuple(routes)

    def build(self, _ctx: PluginContext) -> PluginContribution:
        manifest = self._manifest()
        routes = self.route_specs()
        return PluginContribution(
            adapter_extensions={
                "fastmcp": (
                    {
                        "manifest": manifest.to_dict(),
                        "routes": [route.to_dict() for route in routes],
                    },
                )
            }
        )
