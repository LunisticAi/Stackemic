from __future__ import annotations

from typing import Any, Iterable

from .emit_json import emit_json_for_stack


def build_router_payload(
    stack_factory: Any,
    models: list[Any],
    *,
    base_url: str = "",
    ignore_models: Iterable[str] | None = None,
    export_context: bool = False,
) -> dict[str, Any]:
    return dict(
        emit_json_for_stack(
            stack_factory,
            models,
            base_url=base_url,
            ignore_models=ignore_models or [],
            export_context=export_context,
        )
    )
