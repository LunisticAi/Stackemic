from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Callable, get_type_hints

from stackemic.plugins.sdk import ModelAugmentation, PluginContext, PluginContribution


def utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class _DefaultFactory:
    def __init__(self, default_factory: Callable[[], datetime]) -> None:
        self.default_factory = default_factory


class Timestamps:
    name = "timestamps"

    def __init_subclass__(cls, **kwargs: Any) -> None:
        raise TypeError("Plugin name declarations through model bases are not supported.")

    def __init__(self, *, now_func: Callable[[], datetime] | None = None) -> None:
        self.now_func = now_func or utc_now

    def build(self, ctx: PluginContext) -> PluginContribution:
        return PluginContribution(
            model_augmentations=(ModelAugmentation(name=self.name, apply=self._apply_to_model),)
        )

    @staticmethod
    def get_timestamp_columns() -> dict[str, str]:
        return {"created_at": "datetime", "updated_at": "datetime"}

    def _apply_to_model(self, model: type[Any]) -> type[Any]:
        annotations = dict(getattr(model, "__annotations__", {}) or {})
        try:
            effective_annotations = get_type_hints(model)
        except Exception:
            effective_annotations = annotations
        if "created_at" not in effective_annotations:
            annotations["created_at"] = datetime
            model.created_at = _DefaultFactory(self.now_func)
        if "updated_at" not in effective_annotations:
            annotations["updated_at"] = datetime
            model.updated_at = _DefaultFactory(self.now_func)
        model.__annotations__ = annotations
        model._timestamps_plugin = True
        return model


__all__ = ["Timestamps", "utc_now"]
