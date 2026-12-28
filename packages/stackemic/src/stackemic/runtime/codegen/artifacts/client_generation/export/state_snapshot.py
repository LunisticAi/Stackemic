from __future__ import annotations

from typing import Any


def build_runtime_snapshot(
    stack_factory: Any, models: list[Any]
) -> tuple[Any, dict[str, list[str]], Any]:
    """Build a read-only runtime snapshot for export consumers.

    Returns `(client, capability_map, restore_callback)`.
    """
    runtime_stacks = getattr(stack_factory, "_stacks", None)
    if isinstance(runtime_stacks, list) and runtime_stacks:
        stack_class = runtime_stacks[0]
    else:
        stack_class = stack_factory(*models)
    client = stack_class()

    try:
        methods = list(getattr(client, "get_available_methods")().keys())
    except Exception:
        methods = []

    cap_map: dict[str, list[str]] = {}
    for method_name in methods:
        caps = ["single"]
        for prefix, mode in (("async_", "async"), ("cached_", "cached")):
            if hasattr(client, f"{prefix}{method_name}"):
                caps.append(mode)
        cap_map[method_name] = caps

    def restore() -> None:
        return None

    return client, cap_map, restore


__all__ = ["build_runtime_snapshot"]
