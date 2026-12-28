"""Default MCP server instructions rendered from the owning Stack documentation."""

from __future__ import annotations

from types import SimpleNamespace

from stackemic.adapters.sdk.stack_documentation import stack_documentation_instructions
from stackemic.core.contracts.config import ConfigGraph, RouteSpec, StackSpec


def _ctx(*specs: StackSpec):
    graph = ConfigGraph(defer_hash=True)
    for spec in specs:
        graph.add_stack(spec)
    return SimpleNamespace(config=graph)


def _route(spec: StackSpec, name: str = "list"):
    return RouteSpec(
        id=f"global:{spec.name}:{name}:GET:/{spec.name.lower()}/{name}",
        owner=spec.name,
        path=f"/{spec.name.lower()}/{name}",
        http_method="GET",
        method_name=name,
        stack_name=spec.name,
        stack_scope_id=spec.stack_scope_id,
    )


def _spec(name: str, summary: str = "", description: str = ""):
    return StackSpec(
        name=name,
        primary="Item",
        stack_scope_id=f"scope-{name}",
        doc={"summary": summary, "description": description},
    )


def test_one_owner_renders_its_text_alone():
    task = _spec("Task", "Task overview.", "Task details.")
    routes = [_route(task, "list"), _route(task, "get")]
    assert stack_documentation_instructions(_ctx(task), routes) == (
        "Task overview.\n\nTask details."
    )


def test_two_owners_render_one_block_each_in_route_order():
    task = _spec("Task", "Task overview.")
    project = _spec("Project", "Project overview.")
    routes = [_route(project), _route(task), _route(project, "get")]
    assert stack_documentation_instructions(_ctx(task, project), routes) == (
        f"## {project.id}\n\nProject overview.\n\n## {task.id}\n\nTask overview."
    )


def test_no_documentation_yields_none():
    task = _spec("Task")
    assert stack_documentation_instructions(_ctx(task), [_route(task)]) is None
    assert stack_documentation_instructions(_ctx(task), []) is None


def test_owner_with_summary_only():
    task = _spec("Task", "Only a summary.")
    assert stack_documentation_instructions(_ctx(task), [_route(task)]) == "Only a summary."
