"""The tool argument that carries the idempotency key of one call."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Annotated, Any

from pydantic import Field
from stackemic.adapters.sdk import ResolvedEndpointArgument

IDEMPOTENCY_ARGUMENT = "idempotency_key"
IDEMPOTENCY_HEADER = "idempotency-key"

# The published schema states the limits. The Idempotency plugin enforces the length, so a
# long key gets the same error code as it does over HTTP.
IDEMPOTENCY_KEY_ANNOTATION = Annotated[
    str,
    Field(
        description=(
            "A key for this one change. Use a new UUID for each new change. To retry a call "
            "whose result you did not get, send the same key and the same arguments again: "
            "the change is then applied only once."
        ),
        json_schema_extra={"minLength": 1, "maxLength": 255},
    ),
]


def tool_needs_idempotency_key(mapping: Any) -> bool:
    return mapping.kind == "tool" and bool(
        getattr(mapping.route_spec, "idempotency_enabled", False)
    )


def reject_reserved_argument(
    arguments: Iterable[ResolvedEndpointArgument], *, surface_name: str, route_id: str
) -> None:
    """Refuse an exposed endpoint argument that has the name of the key argument."""

    for argument in arguments:
        if not argument.hidden and argument.public_name == IDEMPOTENCY_ARGUMENT:
            raise ValueError(
                f"MCP surface {surface_name!r} endpoint {route_id!r}: argument "
                f"{IDEMPOTENCY_ARGUMENT!r} is reserved for the key of an idempotent tool. "
                f"Rename it, for example arguments={{{argument.name!r}: "
                '{"name": "request_key"}}.'
            )


__all__ = [
    "IDEMPOTENCY_ARGUMENT",
    "IDEMPOTENCY_HEADER",
    "IDEMPOTENCY_KEY_ANNOTATION",
    "reject_reserved_argument",
    "tool_needs_idempotency_key",
]
