from __future__ import annotations

from pathlib import Path


def test_makefile_installs_and_verifies_local_mcp_wheels() -> None:
    root = Path(__file__).resolve().parents[5]
    makefile = (root / "Makefile").read_text(encoding="utf-8")

    assert "preprod-install: preprod-build" in makefile
    assert "preprod-verify:" in makefile
    assert "preprod-info:" in makefile
    assert "packages/tooling/mcp-server" in makefile
    assert '$(UV) tool install --force "$$mcp_wheel"' in makefile
    assert '--with "$$stackemic_core_wheel"' in makefile
    assert '--with "$$fastmcp_wheel"' in makefile
    assert "starlette_wheel=" not in makefile
    assert "scripts/smoke_installed.py" in makefile
    assert '--workspace "$(PROJECT)"' in makefile
    assert "$(shell $(UV) tool dir --bin 2>/dev/null)" in makefile
    assert "$(shell $(UV) tool dir 2>/dev/null)" in makefile
    assert "cd / &&" in makefile


def test_preprod_smoke_script_is_repository_owned() -> None:
    root = Path(__file__).resolve().parents[2]
    script = root / "scripts/smoke_installed.py"

    assert script.is_file()
    source = script.read_text(encoding="utf-8")
    assert "StdioTransport" in source
    assert "Client(transport, timeout=180)" in source
    assert 'parser.add_argument("--workspace", type=Path)' in source
    assert 'await client.call_tool("project_inspect"' in source
    assert 'await client.call_tool("project_graph_page"' in source
    assert '"project_graph_search"' in source
    assert '"project_graph_item"' in source
    assert (
        "candidate_validation = _decode_tool_result(\n"
        '                await client.call_tool("project_validate"' in source
    )
    assert 'await client.call_tool("projects_list"' in source
    assert 'await client.call_tool("projects_get"' in source
    assert '"projects_inspect"' not in source
    assert '"projects_validate"' not in source
    assert 'await client.call_tool("runtime_apps"' in source
    assert 'await client.call_tool("runtime_instances"' in source
    assert "project_explain_endpoint" in source
    assert "project_explain_method_state" not in source
    assert "stackemic://project/graph" in source
    assert "stackemic://project/graph/manifest" in source
    assert "stackemic://project/graph/{project_id}" in source
    assert '"workspace.' not in source
    assert '"lines"' not in source
    assert '{"text":' not in source
    assert 'result["valid"] is not True' in source
