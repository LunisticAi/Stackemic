from __future__ import annotations

from typing import Any, Iterable, Type

from stackemic.plugins.sdk import PluginScope


def register_runtime_stacks(
    instance: Any,
    stacks: Iterable[Type],
    *,
    allow_empty: bool = False,
) -> tuple[list[Type], list[tuple[PluginScope, Any]]]:
    stacks_list = list(stacks)
    if not stacks_list and not allow_empty:
        raise ValueError("Stackemic requires at least one stack.")
    scoped_runtime_plugins: list[tuple[PluginScope, Any]] = []
    for stack in stacks_list:
        stack_cls = instance._register(stack)
        scope_id = str(getattr(stack_cls, "_stack_scope_id", "") or "")
        if not scope_id:
            continue
        scope = PluginScope(
            kind="stack",
            id=scope_id,
            name=stack_cls.__name__,
            stack_name=stack_cls.__name__,
        )
        disabled_names = {
            str(getattr(plugin, "name", "") or "").strip()
            for plugin in tuple(getattr(stack_cls, "get_disabled_plugins", lambda: ())() or ())
        }
        disabled_names.update(
            str(getattr(plugin, "name", "") or "").strip()
            for plugin in tuple(getattr(instance, "disabled_plugins", ()) or ())
        )
        for plugin in tuple(getattr(stack_cls, "get_plugins", lambda: ())() or ()):
            if str(getattr(plugin, "name", "") or "").strip() in disabled_names:
                continue
            scoped_runtime_plugins.append((scope, plugin))
    return stacks_list, scoped_runtime_plugins
