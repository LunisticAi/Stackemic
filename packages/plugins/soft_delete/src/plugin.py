from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Optional

from stackemic.plugins.sdk import ModelAugmentation, PluginContext, PluginContribution


class SoftDelete:
    name = "soft_delete"

    def __init_subclass__(cls, **kwargs: Any) -> None:
        raise TypeError("Plugin name declarations through model bases are not supported.")

    def build(self, ctx: PluginContext) -> PluginContribution:
        return PluginContribution(
            model_augmentations=(ModelAugmentation(name=self.name, apply=self._apply_to_model),)
        )

    @staticmethod
    def get_soft_delete_column() -> str:
        return "deleted_at"

    @staticmethod
    def filter_active(query: Any) -> Any:
        entity = _query_entity(query)
        if entity is None or not hasattr(entity, "deleted_at") or not hasattr(query, "filter"):
            return query
        return query.filter(entity.deleted_at.is_(None))

    @staticmethod
    def include_deleted(query: Any) -> Any:
        return query

    @staticmethod
    def only_deleted(query: Any) -> Any:
        entity = _query_entity(query)
        if entity is None or not hasattr(entity, "deleted_at") or not hasattr(query, "filter"):
            return query
        return query.filter(entity.deleted_at.is_not(None))

    def _apply_to_model(self, model: type[Any]) -> type[Any]:
        annotations = dict(getattr(model, "__annotations__", {}) or {})
        if "deleted_at" not in annotations:
            annotations["deleted_at"] = Optional[datetime]
        model.__annotations__ = annotations

        def soft_delete(self: Any) -> None:
            self.deleted_at = datetime.now(timezone.utc).replace(tzinfo=None)

        def restore(self: Any) -> None:
            self.deleted_at = None

        def is_deleted(self: Any) -> bool:
            return getattr(self, "deleted_at", None) is not None

        if "soft_delete" not in model.__dict__:
            model.soft_delete = soft_delete
        if "restore" not in model.__dict__:
            model.restore = restore
        if "is_deleted" not in model.__dict__:
            model.is_deleted = property(is_deleted)
        model._soft_delete_plugin = True
        return model


def _query_entity(query: Any) -> Any:
    descriptions = getattr(query, "column_descriptions", None)
    if descriptions:
        try:
            return descriptions[0].get("entity")
        except Exception:
            return None
    return None


__all__ = ["SoftDelete"]
