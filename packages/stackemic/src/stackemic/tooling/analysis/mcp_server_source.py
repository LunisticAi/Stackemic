"""Read the endpoint selection and literal names of one ``fastmcp.server(...)`` call."""

from __future__ import annotations

import ast
from collections.abc import Iterator
from pathlib import Path
from typing import Literal

from .source_types import (
    SourceMcpEndpoint,
    SourceMcpServer,
    SourceRange,
    SourceStringValue,
)

Layer = Literal["endpoints", "common", "extend"]
_COMPONENTS = ("tool", "prompt", "resource")


def _range(path: Path, node: ast.AST) -> SourceRange:
    line = getattr(node, "lineno", 1)
    col = getattr(node, "col_offset", 0)
    return SourceRange(
        path=path,
        start_line=line,
        start_col=col,
        end_line=getattr(node, "end_lineno", line) or line,
        end_col=getattr(node, "end_col_offset", col) or col,
    )


def _string(path: Path, node: ast.AST | None) -> SourceStringValue | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return SourceStringValue(value=node.value, range=_range(path, node))
    return None


def _is_false(node: ast.AST) -> bool:
    return isinstance(node, ast.Constant) and node.value is False


def _items(node: ast.Dict) -> Iterator[tuple[str, ast.AST]]:
    for key, value in zip(node.keys, node.values):
        if isinstance(key, ast.Constant) and isinstance(key.value, str):
            yield key.value, value


def _endpoint(
    path: Path, layer: Layer, selector: ast.Constant, options: ast.AST | None
) -> SourceMcpEndpoint:
    fields = dict(_items(options)) if isinstance(options, ast.Dict) else {}
    components = frozenset(
        key for key in _COMPONENTS if key in fields and not _is_false(fields[key])
    )

    def component_name(key: str) -> SourceStringValue | None:
        value = fields.get(key)
        if not isinstance(value, ast.Dict):
            return None
        return _string(path, dict(_items(value)).get("name"))

    return SourceMcpEndpoint(
        layer=layer,
        selector=str(selector.value),
        range=_range(path, selector),
        name=_string(path, fields.get("name")),
        tool_name=component_name("tool"),
        prompt_name=component_name("prompt"),
        components=components,
    )


def _selection(path: Path, layer: Layer, node: ast.AST) -> list[SourceMcpEndpoint] | None:
    """The selectors of one layer, or ``None`` when the layer is not a literal."""

    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return [_endpoint(path, layer, node, None)]
    if isinstance(node, ast.Dict):
        return [
            _endpoint(path, layer, key, value)
            for key, value in zip(node.keys, node.values)
            if isinstance(key, ast.Constant) and isinstance(key.value, str)
        ]
    if isinstance(node, (ast.List, ast.Tuple)):
        found: list[SourceMcpEndpoint] = []
        for entry in node.elts:
            nested = _selection(path, layer, entry)
            if nested is None:
                return None
            found.extend(nested)
        return found
    return None


def mcp_server_call(path: Path, call: ast.Call) -> SourceMcpServer:
    """The selection of one ``fastmcp.server`` call, read from its literals only."""

    layers: dict[str, ast.AST] = {
        keyword.arg: keyword.value
        for keyword in call.keywords
        if keyword.arg in {"endpoints", "common", "extend"}
    }
    if len(call.args) > 1:
        layers.setdefault("endpoints", call.args[1])
    endpoints: list[SourceMcpEndpoint] = []
    literal = True
    for layer in ("endpoints", "common", "extend"):
        node = layers.get(layer)
        if node is None or (isinstance(node, ast.Constant) and node.value is None):
            continue
        found = _selection(path, layer, node)  # type: ignore[arg-type]
        if found is None:
            literal = literal and layer != "endpoints"
            continue
        endpoints.extend(found)
    endpoints_node = layers.get("endpoints")
    return SourceMcpServer(
        range=_range(path, call.func),
        endpoints=tuple(endpoints),
        endpoints_omitted=endpoints_node is None
        or (isinstance(endpoints_node, ast.Constant) and endpoints_node.value is None),
        endpoints_literal=literal,
    )


__all__ = ["mcp_server_call"]
