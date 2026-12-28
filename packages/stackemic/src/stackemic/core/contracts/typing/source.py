"""Source-only annotation normalization without application imports."""

from __future__ import annotations

import ast
from typing import Mapping

from .common import (
    CanonicalAnnotation,
    _canonical_literal_value,
    _canonical_union,
    _is_request_optional_extension,
    _normalize_name,
)


def canonical_source_annotation(
    annotation: str,
    *,
    aliases: Mapping[str, str] | None = None,
) -> CanonicalAnnotation:
    """Normalize a source annotation without importing or evaluating application code."""
    text = str(annotation or "").strip()
    if text.startswith("<class '") and text.endswith("'>"):
        text = text[len("<class '") : -len("'>")]
    if not text:
        return CanonicalAnnotation("any")
    try:
        expression = ast.parse(text, mode="eval").body
    except SyntaxError:
        return CanonicalAnnotation("name", _normalize_name(_resolve_alias(text, aliases or {})))
    return _canonical_source_node(expression, aliases or {})


def source_annotations_equivalent(
    expected: str,
    authored: str,
    *,
    aliases: Mapping[str, str] | None = None,
) -> bool:
    """Return whether two source annotations express the same value type."""
    return canonical_source_annotation(expected, aliases=aliases) == canonical_source_annotation(
        authored,
        aliases=aliases,
    )


def source_field_request_annotation_compatible(
    expected: str,
    authored: str,
    *,
    default: str | None,
    aliases: Mapping[str, str] | None = None,
) -> bool:
    """Source-only equivalent of ``field_request_annotation_compatible``."""
    expected_shape = canonical_source_annotation(expected, aliases=aliases)
    authored_shape = canonical_source_annotation(authored, aliases=aliases)
    return expected_shape == authored_shape or (
        default == "None" and _is_request_optional_extension(expected_shape, authored_shape)
    )


def _canonical_source_node(
    node: ast.AST,
    aliases: Mapping[str, str],
) -> CanonicalAnnotation:
    if isinstance(node, ast.Constant):
        if node.value is None:
            return CanonicalAnnotation("none")
        if node.value is Ellipsis:
            return CanonicalAnnotation("ellipsis")
        if isinstance(node.value, str):
            return canonical_source_annotation(node.value, aliases=aliases)
        return CanonicalAnnotation("literal", repr(node.value))
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
        return _canonical_union(
            (
                _canonical_source_node(node.left, aliases),
                _canonical_source_node(node.right, aliases),
            )
        )
    if isinstance(node, ast.Subscript):
        raw_name = _source_name(node.value)
        resolved_name = _normalize_name(_resolve_alias(raw_name, aliases))
        items = _subscript_items(node.slice)
        if resolved_name in {"Annotated", "Mapped", "stackemic.schema.Mapped"}:
            return (
                _canonical_source_node(items[0], aliases) if items else CanonicalAnnotation("any")
            )
        if resolved_name == "Optional":
            value = (
                _canonical_source_node(items[0], aliases) if items else CanonicalAnnotation("any")
            )
            return _canonical_union((value, CanonicalAnnotation("none")))
        if resolved_name == "Union":
            return _canonical_union(_canonical_source_node(item, aliases) for item in items)
        if resolved_name == "Literal":
            return CanonicalAnnotation(
                "generic",
                "Literal",
                tuple(_canonical_source_literal(item) for item in items),
            )
        if resolved_name == "Callable":
            parameters = (
                _canonical_source_callable_parameters(items[0], aliases)
                if items
                else CanonicalAnnotation("ellipsis")
            )
            return_annotation = (
                _canonical_source_node(items[1], aliases)
                if len(items) > 1
                else CanonicalAnnotation("any")
            )
            return CanonicalAnnotation(
                "generic",
                "Callable",
                (parameters, return_annotation),
            )
        return CanonicalAnnotation(
            "generic",
            resolved_name,
            tuple(_canonical_source_node(item, aliases) for item in items),
        )
    if isinstance(node, (ast.Name, ast.Attribute)):
        resolved_name = _normalize_name(_resolve_alias(_source_name(node), aliases))
        if resolved_name == "Any":
            return CanonicalAnnotation("any")
        if resolved_name == "None":
            return CanonicalAnnotation("none")
        return CanonicalAnnotation("name", resolved_name)
    if isinstance(node, (ast.List, ast.Tuple)):
        return CanonicalAnnotation(
            "generic",
            "tuple",
            tuple(_canonical_source_node(item, aliases) for item in node.elts),
        )
    try:
        rendered = ast.unparse(node)
    except Exception:
        rendered = ""
    return CanonicalAnnotation("name", _normalize_name(rendered) or "unknown")


def _subscript_items(node: ast.AST) -> tuple[ast.AST, ...]:
    return tuple(node.elts) if isinstance(node, ast.Tuple) else (node,)


def _source_name(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        prefix = _source_name(node.value)
        return f"{prefix}.{node.attr}" if prefix else node.attr
    try:
        return ast.unparse(node)
    except Exception:
        return ""


def _resolve_alias(name: str, aliases: Mapping[str, str]) -> str:
    resolved = name
    seen: set[str] = set()
    while True:
        head, separator, tail = resolved.partition(".")
        target = aliases.get(head)
        if target is None or head in seen:
            return resolved
        seen.add(head)
        resolved = f"{target}.{tail}" if separator and tail else target


def _canonical_source_callable_parameters(
    node: ast.AST,
    aliases: Mapping[str, str],
) -> CanonicalAnnotation:
    if isinstance(node, ast.Constant) and node.value is Ellipsis:
        return CanonicalAnnotation("ellipsis")
    if isinstance(node, (ast.List, ast.Tuple)):
        return CanonicalAnnotation(
            "parameters",
            args=tuple(_canonical_source_node(item, aliases) for item in node.elts),
        )
    return _canonical_source_node(node, aliases)


def _canonical_source_literal(node: ast.AST) -> CanonicalAnnotation:
    if isinstance(node, ast.Constant):
        return _canonical_literal_value(node.value)
    return CanonicalAnnotation("literal", ast.unparse(node))
