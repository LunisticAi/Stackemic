"""Exercise an installed stackemic-mcp command over real stdio transport."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
from collections.abc import Sequence
from pathlib import Path
from tempfile import TemporaryDirectory

import toon_format
from fastmcp import Client
from fastmcp.client.transports import StdioTransport


def _decode_tool_result(result: object) -> dict[str, object]:
    content = result.content  # type: ignore[attr-defined]
    assert len(content) == 1
    assert content[0].type == "text"
    return toon_format.decode(content[0].text)


async def _smoke(command: Path, workspace: Path) -> dict[str, object]:
    env = os.environ.copy()
    env.pop("PYTHONPATH", None)
    env["STACKEMIC_CACHE_DIR"] = str(workspace / ".stackemic-cache")
    transport = StdioTransport(
        command=str(command),
        args=["--project-root", str(workspace), "--enable-runtime-control"],
        env=env,
        cwd=str(workspace),
    )
    async with Client(transport, timeout=180) as client:
        tools = sorted(tool.name for tool in await client.list_tools())
        resource_templates = {
            str(getattr(resource, "uri_template", ""))
            for resource in await client.list_resource_templates()
        }
        graph = await client.read_resource("stackemic://project/graph")
        manifest_resource = await client.read_resource("stackemic://project/graph/manifest")
        graph_payload = json.loads(graph[0].text)
        manifest_payload = json.loads(manifest_resource[0].text)
        endpoints = graph_payload["graph"]["endpoints"]
        if not endpoints:
            raise RuntimeError("installed stackemic-mcp found no endpoints")
        expected_endpoint = None
        validated = None
        checked_paths: set[str] = set()
        for candidate in endpoints:
            candidate_path = candidate["path"]
            if candidate_path in checked_paths:
                continue
            checked_paths.add(candidate_path)
            candidate_validation = _decode_tool_result(
                await client.call_tool("project_validate", {"paths": [candidate_path]})
            )
            if candidate_validation["valid"] is True:
                expected_endpoint = candidate
                validated = candidate_validation
                break
        if expected_endpoint is None or validated is None:
            raise RuntimeError("installed stackemic-mcp found no valid endpoint source")
        selected_paths = [expected_endpoint["path"]]
        inspected = await client.call_tool("project_inspect", {"paths": selected_paths})
        graph_page = await client.call_tool("project_graph_page", {"kind": "endpoints"})
        graph_search = await client.call_tool(
            "project_graph_search", {"query": expected_endpoint["id"], "kinds": ["endpoints"]}
        )
        graph_item = await client.call_tool(
            "project_graph_item", {"kind": "endpoints", "item_id": expected_endpoint["id"]}
        )
        endpoint = await client.call_tool(
            "project_explain_endpoint",
            {
                "endpoint_id": expected_endpoint["id"],
                "paths": selected_paths,
            },
        )
        projects = await client.call_tool("projects_list", {})
        projects_data = _decode_tool_result(projects)
        project_id = next(
            item["project_id"] for item in projects_data["items"] if item["primary"] is True
        )
        project = await client.call_tool("projects_get", {"project_id": project_id})
        project_inspection = await client.call_tool(
            "project_inspect", {"project_id": project_id, "paths": selected_paths}
        )
        project_validation = await client.call_tool(
            "project_validate", {"project_id": project_id, "paths": selected_paths}
        )
        selected_graph = await client.read_resource(f"stackemic://project/graph/{project_id}")
        selected_manifest = await client.read_resource(
            f"stackemic://project/graph/manifest/{project_id}"
        )
        runtime_apps = await client.call_tool("runtime_apps", {})
        runtime_instances = await client.call_tool("runtime_instances", {"per_page": 1})
    return {
        "endpoint": _decode_tool_result(endpoint)["endpoint"]["id"],
        "files": graph_payload["summary"]["files"],
        "graph_item": _decode_tool_result(graph_item)["item"]["id"],
        "graph_page_items": len(_decode_tool_result(graph_page)["items"]),
        "graph_search_items": len(_decode_tool_result(graph_search)["items"]),
        "inspected_files": _decode_tool_result(inspected)["summary"]["files"],
        "manifest_endpoints": manifest_payload["counts"]["endpoints"],
        "models": graph_payload["summary"]["models"],
        "project": _decode_tool_result(project)["project_id"],
        "project_inspected_files": _decode_tool_result(project_inspection)["summary"]["files"],
        "project_valid": _decode_tool_result(project_validation)["valid"],
        "selected_graph_project": json.loads(selected_graph[0].text)["project"]["project_id"],
        "selected_manifest_project": json.loads(selected_manifest[0].text)["project"]["project_id"],
        "runtime_control_enabled": _decode_tool_result(runtime_apps)["control_enabled"],
        "runtime_instances_bounded": len(_decode_tool_result(runtime_instances)["items"]),
        "resource_templates": sorted(resource_templates),
        "tools": tools,
        "valid": validated["valid"],
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--command", type=Path, required=True)
    parser.add_argument("--workspace", type=Path)
    args = parser.parse_args(argv)
    command = args.command.expanduser().resolve()
    if not command.is_file() or not os.access(command, os.X_OK):
        raise SystemExit(f"stackemic-mcp command is not executable: {command}")

    if args.workspace is not None:
        workspace = args.workspace.expanduser().resolve()
        if not workspace.is_dir():
            raise SystemExit(f"Stackemic MCP workspace is not a directory: {workspace}")
        result = asyncio.run(_smoke(command, workspace))
    else:
        with TemporaryDirectory(prefix="stackemic-mcp-preprod-") as temporary:
            workspace = Path(temporary)
            (workspace / "app.py").write_text(
                (
                    "from stackemic import BaseModel, GET, Stack\n\n"
                    "class User(Stack(BaseModel)):\n"
                    "    @GET\n"
                    "    def list(self) -> list[object]:\n"
                    "        return []\n"
                ),
                encoding="utf-8",
            )
            result = asyncio.run(_smoke(command, workspace))

    expected_tools = [
        "project_explain_endpoint",
        "project_graph_item",
        "project_graph_page",
        "project_graph_search",
        "project_inspect",
        "project_validate",
        "projects_get",
        "projects_list",
        "runtime_apps",
        "runtime_debug",
        "runtime_instances",
        "runtime_logs",
        "runtime_restart",
        "runtime_start",
        "runtime_status",
        "runtime_stop",
    ]
    if (
        result["tools"] != expected_tools
        or not isinstance(result["endpoint"], str)
        or result["graph_item"] != result["endpoint"]
        or result["graph_page_items"] < 1
        or result["graph_search_items"] < 1
        or not isinstance(result["files"], int)
        or result["files"] < 1
        or result["inspected_files"] != 1
        or result["manifest_endpoints"] < 1
        or not isinstance(result["models"], int)
        or result["models"] < 1
        or not isinstance(result["project"], str)
        or result["project_inspected_files"] != 1
        or result["project_valid"] is not True
        or result["selected_graph_project"] != result["project"]
        or result["selected_manifest_project"] != result["project"]
        or result["runtime_control_enabled"] is not True
        or result["runtime_instances_bounded"] > 1
        or result["resource_templates"]
        != [
            "stackemic://project/graph/manifest/{project_id}",
            "stackemic://project/graph/{project_id}",
            "stackemic://tool-results/{snapshot_id}{?path,page,page_size}",
        ]
        or result["valid"] is not True
    ):
        raise SystemExit(f"installed stackemic-mcp smoke failed: {result!r}")
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
