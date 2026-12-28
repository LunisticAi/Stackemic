"""Editor warnings for MCP tool and prompt names that some MCP clients refuse."""

from __future__ import annotations

from pathlib import Path

from stackemic.tooling.analysis.analysis_rules import run_all_rules
from stackemic.tooling.analysis.metadata_types import (
    MetadataArtifacts,
    MetadataRoute,
    MetadataSnapshot,
    MetadataSource,
)
from stackemic.tooling.analysis.reconciler import reconcile_source_metadata
from stackemic.tooling.analysis.rules_mcp_names import check_mcp_names
from stackemic.tooling.analysis.source_index import index_source

CODE = "STACKEMIC_MCP_NAME_NOT_PORTABLE"
LONG_OWNER = "WorkspaceAdministration"
LONG_METHOD = "inspect_every_registered_account"


def _route(owner: str, method_name: str, *, stack_name: str | None = None) -> MetadataRoute:
    return MetadataRoute(
        id=f"{owner}:GET:/{method_name}",
        owner=owner,
        path=f"/{method_name}",
        http_method="GET",
        method_name=method_name,
        stack_name=stack_name,
    )


ROUTES = (
    _route("Task", "list"),
    _route(LONG_OWNER, LONG_METHOD, stack_name="Admin"),
)


def _document(code: str, routes: tuple[MetadataRoute, ...] = ROUTES):
    source_index = index_source(Path("/tmp/mcp.py"), code)
    snapshot = MetadataSnapshot(
        config={},
        models={},
        routes=routes,
        stacks={},
        source=MetadataSource(),
        artifacts=MetadataArtifacts(),
    )
    return reconcile_source_metadata(source_index, snapshot, source_module="mcp")


def _found(code: str, routes: tuple[MetadataRoute, ...] = ROUTES):
    return [d for d in check_mcp_names(_document(code, routes)) if d.code == CODE]


def _text(code: str, diagnostic) -> str:
    line = code.splitlines()[diagnostic.range.start_line - 1]
    return line[diagnostic.range.start_col : diagnostic.range.end_col]


def test_long_explicit_name_warns_on_the_name_value() -> None:
    code = """
api.fastmcp.server(
    "tools",
    {"Task.list": {"name": "tasks.list_every_task_of_every_project_now"}},
)
"""
    (diagnostic,) = _found(code)

    assert diagnostic.severity == "warning"
    assert "tasks_list_every_task_of_every_project_now" in diagnostic.message
    assert "more than 32" in diagnostic.message
    assert _text(code, diagnostic) == '"tasks.list_every_task_of_every_project_now"'


def test_component_names_and_extend_names_are_checked() -> None:
    code = """
api.fastmcp.server(
    "tools",
    [{"Task.list": {"tool": {"name": "3d.render"}, "prompt": {"name": "ok.prompt"}}}],
    extend={"Task.list": {"name": "x" * 1}},
)
api.fastmcp.server("other", ["Task.list"], extend={"Task.list": {"name": "y.zzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzz"}})
"""
    texts = sorted(_text(code, d) for d in _found(code))

    assert texts == ['"3d.render"', f'"y.{"z" * 40}"']


def test_default_name_of_an_exact_selector_warns_on_the_selector() -> None:
    code = f"""
api.fastmcp.server("tools", ["Task.list", "{LONG_OWNER}.{LONG_METHOD}"])
"""
    (diagnostic,) = _found(code)

    assert _text(code, diagnostic) == f'"{LONG_OWNER}.{LONG_METHOD}"'
    assert f"endpoint '{LONG_OWNER}.{LONG_METHOD}'" in diagnostic.message


def test_explicit_name_replaces_the_long_default_name() -> None:
    code = f"""
api.fastmcp.server("tools", {{"{LONG_OWNER}.{LONG_METHOD}": {{"name": "admin.inspect"}}}})
"""
    assert _found(code) == []


def test_expansion_and_omitted_selection_warn_for_each_long_default_name() -> None:
    expansion = """
api.fastmcp.server("tools", ["Admin.*"])
"""
    omitted = """
api.fastmcp.server("tools")
"""
    (by_stack,) = _found(expansion)
    (by_default,) = _found(omitted)

    assert _text(expansion, by_stack) == '"Admin.*"'
    assert _text(omitted, by_default) == "api.fastmcp.server"


def test_resource_only_endpoint_has_no_tool_name_warning() -> None:
    code = f"""
api.fastmcp.server(
    "tools",
    {{"{LONG_OWNER}.{LONG_METHOD}": {{"resource": "admin://accounts"}}}},
)
"""
    assert _found(code) == []


def test_default_names_need_the_app_graph() -> None:
    code = """
api.fastmcp.server("tools")
"""
    assert _found(code, routes=()) == []


def test_cli_names_are_never_checked() -> None:
    code = """
api.typer.application({"Task.list": {"name": "tasks.list_every_task_of_every_project_now"}})
"""
    assert _found(code) == []


def test_run_all_rules_reports_the_warning() -> None:
    code = """
api.fastmcp.server("tools", {"Task.list": {"name": "3d.render"}})
"""
    codes = [d.code for d in run_all_rules(_document(code))]

    assert CODE in codes
