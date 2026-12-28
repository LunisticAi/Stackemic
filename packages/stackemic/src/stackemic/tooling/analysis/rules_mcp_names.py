"""Warn about MCP tool and prompt names that some MCP clients refuse.

The rule reads each ``fastmcp.server(...)`` call of the document. It checks every literal
name in the selection, and, with the app graph, the default name of each selected route.
Exact selectors, ``*``, ``<Owner or Stack>.*``, and an omitted selection are read; a
selection that is not a literal is skipped. The server applies the same rule and warns
with ``MCPNameWarning`` when it starts.
"""

from __future__ import annotations

from stackemic.adapters.sdk.mcp_names import mcp_name, mcp_name_problem

from .metadata_types import MetadataRoute
from .reconciled_types import ProjectAnalysis, ReconciledDocument
from .source_types import SourceMcpEndpoint, SourceMcpServer, SourceRange, SourceStringValue
from .types import StackemicDiagnostic

CODE = "STACKEMIC_MCP_NAME_NOT_PORTABLE"


def _published(value: str) -> str | None:
    try:
        return mcp_name(None, None, value)
    except ValueError:
        return None  # the server refuses the name with its own error


def _matches(route: MetadataRoute, selector: str) -> bool:
    return selector in {route.id, f"{route.owner}.{route.method_name}"}


def _selected(
    server: SourceMcpServer, routes: tuple[MetadataRoute, ...]
) -> list[tuple[MetadataRoute, SourceRange]]:
    if server.endpoints_omitted:
        return [(route, server.range) for route in routes]
    selected: list[tuple[MetadataRoute, SourceRange]] = []
    for entry in server.endpoints:
        if entry.layer != "endpoints":
            continue
        if entry.selector == "*":
            members = list(routes)
        elif entry.selector.endswith(".*"):
            group = entry.selector[:-2]
            members = [r for r in routes if group in {r.owner, r.stack_name}]
        else:
            members = [r for r in routes if _matches(r, entry.selector)][:1]
        selected.extend((route, entry.range) for route in members)
    return selected


def _kinds(entries: list[SourceMcpEndpoint]) -> tuple[bool, bool]:
    """Whether the merged options publish a tool and a prompt."""

    components = frozenset().union(*(entry.components for entry in entries))
    tool = "tool" in components or not ({"prompt", "resource"} & components)
    return tool, "prompt" in components


def check_mcp_names(
    context: ReconciledDocument | ProjectAnalysis, *, metadata_trusted: bool = True
) -> list[StackemicDiagnostic]:
    document = context.document if isinstance(context, ProjectAnalysis) else context
    routes = (
        tuple(document.metadata.routes)
        if metadata_trusted and document.metadata is not None
        else ()
    )
    diagnostics: list[StackemicDiagnostic] = []
    seen: set[tuple[int, int, int, int, str]] = set()

    def report(name: str, where: SourceRange, kind: str, endpoint: str) -> None:
        problem = mcp_name_problem(name)
        if problem is None:
            return
        message = f"MCP {kind} of endpoint '{endpoint}': {problem}"
        key = (where.start_line, where.start_col, where.end_line, where.end_col, message)
        if key in seen:
            return
        seen.add(key)
        diagnostics.append(
            StackemicDiagnostic(code=CODE, message=message, severity="warning", range=where)
        )

    def report_literal(value: SourceStringValue | None, kind: str, endpoint: str) -> None:
        if value is not None and (name := _published(value.value)) is not None:
            report(name, value.range, kind, endpoint)

    for server in document.source.mcp_servers:
        for entry in server.endpoints:
            tool, prompt = _kinds([entry])
            report_literal(entry.name, "tool" if tool else "prompt", entry.selector)
            report_literal(entry.tool_name, "tool", entry.selector)
            report_literal(entry.prompt_name, "prompt", entry.selector)
        if not routes or not server.endpoints_literal:
            continue
        for route, where in _selected(server, routes):
            entries = [e for e in server.endpoints if _matches(route, e.selector)]
            if any(entry.name is not None for entry in entries):
                continue
            tool, prompt = _kinds(entries)
            endpoint = f"{route.owner}.{route.method_name}"
            default = mcp_name(route.owner, route.method_name)
            if tool and not any(entry.tool_name for entry in entries):
                report(default, where, "tool", endpoint)
            if prompt and not any(entry.prompt_name for entry in entries):
                report(default, where, "prompt", endpoint)
    return diagnostics


__all__ = ["CODE", "check_mcp_names"]
