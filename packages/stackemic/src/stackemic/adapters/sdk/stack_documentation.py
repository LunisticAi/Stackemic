"""Resolve authored Stack documentation from graph-owned route identity."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from .endpoint_metadata import render_endpoint_help


def stack_documentation_for_route(ctx: Any, route: Any) -> tuple[str, str, str] | None:
    """Return one owning Stack identity and its docs, or no inferred owner."""
    config = getattr(ctx, "config", None)
    specs = tuple(getattr(config, "stacks", {}).values())
    scope = getattr(route, "stack_scope_id", None)
    name = getattr(route, "stack_name", None)
    if scope:
        matches = [spec for spec in specs if spec.stack_scope_id == scope]
        if len(matches) > 1:
            matches = [spec for spec in matches if spec.name == name]
    elif name:
        matches = [spec for spec in specs if not spec.stack_scope_id and spec.name == name]
    else:
        return None
    if len(matches) != 1:
        return None
    spec = matches[0]
    return spec.id, spec.doc["summary"], spec.doc["description"]


def stack_documentation_instructions(ctx: Any, routes: Iterable[Any]) -> str | None:
    """Render the documentation of each distinct owning Stack in route order.

    One documented owner renders its text alone; several render one block per
    owner introduced by ``## <stack id>``. Owners without documentation are
    skipped, and no documented owner yields ``None``.
    """

    blocks: dict[str, str] = {}
    for route in routes:
        owner = stack_documentation_for_route(ctx, route)
        if owner is None or owner[0] in blocks:
            continue
        text = render_endpoint_help(owner[1], owner[2])
        if text:
            blocks[owner[0]] = text
    if not blocks:
        return None
    if len(blocks) == 1:
        return next(iter(blocks.values()))
    return "\n\n".join(f"## {stack_id}\n\n{text}" for stack_id, text in blocks.items())
