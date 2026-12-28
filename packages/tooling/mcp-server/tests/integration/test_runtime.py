from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path

import pytest
import toon_format
from fastmcp import Client
from fastmcp.client.transports import StdioTransport
from stackemic.runtime.application_service.file_exports import APPLICATION_EXPORT_VALUE
from stackemic_mcp.app import create_app
from stackemic_mcp.domains.project import Project
from stackemic_mcp.domains.projects import Projects
from stackemic_mcp.domains.runtime import Runtime

EXPECTED_TOOLS = {
    "projects_get",
    "projects_list",
    "runtime_apps",
    "runtime_debug",
    "runtime_instances",
    "runtime_logs",
    "runtime_status",
    "project_explain_endpoint",
    "project_graph_item",
    "project_graph_page",
    "project_graph_search",
    "project_inspect",
    "project_validate",
}

EXPECTED_RESOURCES = {
    "stackemic://project/graph",
    "stackemic://project/graph/manifest",
}


def _decode_tool_result(result: object) -> dict[str, object]:
    content = result.content  # type: ignore[attr-defined]
    assert len(content) == 1
    assert content[0].type == "text"
    return toon_format.decode(content[0].text)


def _write_app(root: Path) -> Path:
    path = root / "app.py"
    path.write_text(
        (
            "from stackemic import BaseModel, GET, Stack\n\n"
            "class User(Stack(BaseModel)):\n"
            "    @GET\n"
            "    def list(self) -> list[object]:\n"
            "        return []\n"
        ),
        encoding="utf-8",
    )
    return path


def _write_project(root: Path, name: str) -> None:
    root.mkdir(exist_ok=True)
    (root / "pyproject.toml").write_text(
        f"[project]\nname = {name!r}\ndependencies = ['stackemic>=0.3']\n",
        encoding="utf-8",
    )
    _write_app(root)


def _write_app_with_positional_only_helper(root: Path) -> Path:
    path = _write_app(root)
    path.write_text(
        path.read_text(encoding="utf-8")
        + (
            "\nclass Helper:\n"
            "    def resolve(self, enabled: bool = True, /) -> bool:\n"
            "        return enabled\n"
        ),
        encoding="utf-8",
    )
    return path


@pytest.mark.integration
@pytest.mark.asyncio
async def test_developer_mcp_is_generated_from_stackemic_routes(tmp_path: Path) -> None:
    _write_app(tmp_path)
    runtime = create_app(tmp_path)

    assert {route.method_name for route in runtime.config.routes} == {
        "apps",
        "debug",
        "explain_endpoint",
        "get",
        "graph",
        "graph_item",
        "graph_manifest",
        "graph_page",
        "graph_search",
        "selected_graph",
        "selected_graph_manifest",
        "inspect",
        "instances",
        "list",
        "logs",
        "restart",
        "start",
        "status",
        "stop",
        "validate",
    }
    output = runtime.outputs["fastmcp"].target
    assert output.mounts == ()
    assert output.runtime_mounts == ()
    assert runtime.mcp.names() == ("developer",)
    assert runtime._stacks == [Project, Projects, Runtime]

    async with runtime.mcp.client("developer") as client:
        tools = {tool.name for tool in await client.list_tools()}
        resources = {str(resource.uri) for resource in await client.list_resources()}
        result = await client.call_tool("project_inspect", {"paths": ["app.py"]})
        graph_page = await client.call_tool(
            "project_graph_page", {"kind": "endpoints", "paths": ["app.py"]}
        )
        projects = await client.call_tool("projects_list", {})
        apps = await client.call_tool("runtime_apps", {})

    assert tools == EXPECTED_TOOLS
    assert resources == EXPECTED_RESOURCES
    assert _decode_tool_result(result)["ok"] is True
    assert _decode_tool_result(result)["summary"]["models"] == 1
    assert _decode_tool_result(graph_page)["items"][0]["id"] == "User.list"
    assert _decode_tool_result(projects)["items"][0]["primary"] is True
    assert isinstance(_decode_tool_result(apps)["installed"], list)


@pytest.mark.integration
@pytest.mark.asyncio
async def test_fastmcp_client_covers_every_tool_and_failure_boundary(tmp_path: Path) -> None:
    _write_app(tmp_path)
    outside = tmp_path.parent / "outside.py"
    outside.write_text("value = 1\n", encoding="utf-8")
    (tmp_path / "linked.py").symlink_to(outside)
    runtime = create_app(tmp_path)

    async with runtime.mcp.client("developer") as client:
        assert isinstance(client, Client)
        endpoint = await client.call_tool(
            "project_explain_endpoint",
            {"endpoint_id": "User.list", "paths": ["app.py"]},
        )
        unknown = await client.call_tool(
            "project_explain_endpoint",
            {"endpoint_id": "Missing.get", "paths": ["app.py"]},
        )
        escaped = await client.call_tool_mcp(
            "project_inspect",
            {"paths": ["../outside.py"]},
        )
        symlinked = await client.call_tool_mcp(
            "project_validate",
            {"paths": ["linked.py"]},
        )

    assert _decode_tool_result(endpoint)["endpoint"]["id"] == "User.list"
    assert _decode_tool_result(unknown)["ok"] is False
    assert (
        _decode_tool_result(unknown)["diagnostics"][0]["code"] == "STACKEMIC_MCP_ENDPOINT_NOT_FOUND"
    )
    assert escaped.is_error is True
    assert symlinked.is_error is True
    assert escaped.structured_content["detail"]["code"] == "validation_failed"
    assert symlinked.structured_content["detail"]["code"] == "validation_failed"
    assert escaped.meta["stackemic"]["status"] == 422
    assert symlinked.meta["stackemic"]["status"] == 422


@pytest.mark.integration
@pytest.mark.asyncio
async def test_an_agent_cannot_call_a_control_tool_that_is_off(tmp_path: Path) -> None:
    _write_app(tmp_path)
    runtime = create_app(tmp_path, enable_runtime_control=False)

    async with runtime.mcp.client("developer") as client:
        disabled = await client.call_tool_mcp("runtime_start", {"app_name": "missing"})

    assert disabled.is_error is True
    assert "Unknown tool" in disabled.content[0].text


@pytest.mark.integration
@pytest.mark.asyncio
async def test_fastmcp_unknown_runtime_maps_to_not_found(tmp_path: Path) -> None:
    _write_app(tmp_path)
    runtime = create_app(tmp_path)

    async with runtime.mcp.client("developer") as client:
        missing = await client.call_tool_mcp("runtime_status", {"app_name": "missing"})

    assert missing.is_error is True
    assert missing.structured_content["detail"]["code"] == "runtime_app_unknown"
    assert missing.meta["stackemic"]["status"] == 404


@pytest.mark.integration
@pytest.mark.asyncio
async def test_fastmcp_duplicate_workspace_app_maps_to_conflict(tmp_path: Path) -> None:
    _write_app(tmp_path)
    (tmp_path / "pyproject.toml").write_text(
        f"""[project]
name = "primary"
dependencies = ["stackemic>=0.3"]

[project.entry-points."stackemic.apps"]
duplicate = "{APPLICATION_EXPORT_VALUE}"
""",
        encoding="utf-8",
    )
    child = tmp_path / "child"
    child.mkdir()
    (child / "pyproject.toml").write_text(
        f"""[project]
name = "child"
dependencies = ["stackemic>=0.3"]

[project.entry-points."stackemic.apps"]
duplicate = "{APPLICATION_EXPORT_VALUE}"
""",
        encoding="utf-8",
    )
    runtime = create_app(tmp_path, enable_runtime_control=True)

    async with runtime.mcp.client("developer") as client:
        duplicate = await client.call_tool_mcp("runtime_start", {"app_name": "duplicate"})

    assert duplicate.is_error is True
    assert duplicate.structured_content["detail"]["code"] == "runtime_app_not_launchable"
    assert duplicate.meta["stackemic"]["status"] == 409


@pytest.mark.integration
@pytest.mark.asyncio
async def test_fastmcp_client_inspects_positional_only_methods(tmp_path: Path) -> None:
    _write_app_with_positional_only_helper(tmp_path)
    runtime = create_app(tmp_path)

    async with runtime.mcp.client("developer") as client:
        result = await client.call_tool_mcp("project_inspect", {"paths": ["app.py"]})

    assert result.is_error is False
    assert _decode_tool_result(result)["summary"]["models"] == 1


def test_developer_mcp_allows_complete_project_analysis() -> None:
    runtime = create_app(Path(__file__).resolve().parents[5])

    assert runtime.request_timeout_seconds == 120.0


@pytest.mark.integration
@pytest.mark.asyncio
async def test_concurrent_fastmcp_clients_cannot_replace_fixed_project_root(
    tmp_path: Path,
) -> None:
    _write_app(tmp_path)
    advertised_roots = (tmp_path / "client-a", tmp_path / "client-b")
    for root in advertised_roots:
        root.mkdir()
    runtime = create_app(tmp_path)

    async def inspect(advertised_root: Path) -> dict[str, object]:
        async with runtime.mcp.client("developer", roots=[advertised_root]) as client:
            result = await client.call_tool("project_inspect", {"paths": ["app.py"]})
            return _decode_tool_result(result)

    first, second = await asyncio.gather(*(inspect(root) for root in advertised_roots))

    expected_root = str(tmp_path.resolve())
    assert first["project"]["root"] == expected_root
    assert second["project"]["root"] == expected_root
    assert first["project"]["revision"] == second["project"]["revision"]


@pytest.mark.integration
@pytest.mark.asyncio
async def test_developer_mcp_resource_returns_project_graph(tmp_path: Path) -> None:
    (tmp_path / "app.py").write_text("value = 1\n", encoding="utf-8")
    runtime = create_app(tmp_path)

    async with runtime.mcp.client("developer") as client:
        contents = await client.read_resource("stackemic://project/graph")
        manifest_contents = await client.read_resource("stackemic://project/graph/manifest")

    assert len(contents) == 1
    payload = json.loads(contents[0].text)
    assert payload["project"]["root"] == str(tmp_path.resolve())
    assert payload["ok"] is True
    manifest = json.loads(manifest_contents[0].text)
    assert manifest["counts"]["models"] == 0
    assert "graph" not in manifest


@pytest.mark.integration
@pytest.mark.asyncio
async def test_project_tools_target_secondary_without_changing_default_project(
    tmp_path: Path,
) -> None:
    _write_project(tmp_path, "primary")
    secondary = tmp_path / "secondary"
    _write_project(secondary, "secondary")
    runtime = create_app(tmp_path, project_roots=(secondary,))
    async with runtime.mcp.client("developer") as client:
        projects = await client.call_tool("projects_list", {})
        secondary_id = next(
            item["project_id"]
            for item in _decode_tool_result(projects)["items"]
            if item["name"] == "secondary"
        )
        calls = [
            ("project_inspect", {"project_id": secondary_id, "paths": ["app.py"]}),
            ("project_validate", {"project_id": secondary_id, "paths": ["app.py"]}),
            (
                "project_explain_endpoint",
                {"project_id": secondary_id, "endpoint_id": "User.list", "paths": ["app.py"]},
            ),
            (
                "project_graph_page",
                {"project_id": secondary_id, "kind": "models", "paths": ["app.py"]},
            ),
            (
                "project_graph_search",
                {"project_id": secondary_id, "query": "User", "paths": ["app.py"]},
            ),
            (
                "project_graph_item",
                {
                    "project_id": secondary_id,
                    "kind": "models",
                    "item_id": "User",
                    "paths": ["app.py"],
                },
            ),
        ]
        results = [await client.call_tool(name, arguments) for name, arguments in calls]
        default = await client.call_tool("project_inspect", {"paths": ["app.py"]})
        templates = await client.list_resource_templates()
        graph = await client.read_resource(f"stackemic://project/graph/{secondary_id}")
        manifest = await client.read_resource(f"stackemic://project/graph/manifest/{secondary_id}")

    assert all(
        _decode_tool_result(result)["project"]["project_id"] == secondary_id for result in results
    )
    assert _decode_tool_result(default)["project"]["project_id"] != secondary_id
    template_uris = {str(getattr(template, "uri_template", "")) for template in templates}
    assert "stackemic://project/graph/{project_id}" in template_uris
    assert "stackemic://project/graph/manifest/{project_id}" in template_uris
    assert json.loads(graph[0].text)["project"]["project_id"] == secondary_id
    assert json.loads(manifest[0].text)["project"]["project_id"] == secondary_id


@pytest.mark.integration
@pytest.mark.asyncio
async def test_developer_mcp_cli_serves_real_stdio_client(tmp_path: Path) -> None:
    _write_app(tmp_path)
    transport = StdioTransport(
        command=sys.executable,
        args=[
            "-m",
            "stackemic_mcp.server",
            "--project-root",
            str(tmp_path),
        ],
        env=os.environ.copy(),
        cwd=str(tmp_path),
    )

    async with Client(transport, timeout=45) as client:
        assert isinstance(client, Client)
        tools = {tool.name for tool in await client.list_tools()}
        resources = {str(resource.uri) for resource in await client.list_resources()}
        validated = await client.call_tool("project_validate", {"paths": ["app.py"]})
        endpoint = await client.call_tool(
            "project_explain_endpoint",
            {"endpoint_id": "User.list", "paths": ["app.py"]},
        )
        graph = await client.read_resource("stackemic://project/graph")

    assert tools == EXPECTED_TOOLS
    assert resources == EXPECTED_RESOURCES
    assert _decode_tool_result(validated)["valid"] is True
    assert _decode_tool_result(endpoint)["endpoint"]["id"] == "User.list"
    assert json.loads(graph[0].text)["summary"]["models"] == 1
