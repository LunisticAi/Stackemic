from __future__ import annotations

from typing import Any, Iterable

from stackemic.plugins.sdk import ModelAugmentation
from stackemic.runtime.plugins import model_augmentation


def resolve_plugin_state(
    instance: Any,
    *,
    plugins: Iterable[Any] | None,
) -> tuple[list[Any], dict[object, tuple[ModelAugmentation, ...]]]:
    resolved_plugins, resolved_model_plugins = model_augmentation.resolve_plugin_state(
        instance,
        plugins=plugins,
    )
    return list(resolved_plugins), dict(resolved_model_plugins)


__all__ = ["resolve_plugin_state"]
