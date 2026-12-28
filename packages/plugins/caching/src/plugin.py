"""Stackemic cache plugin integration."""

from __future__ import annotations

import functools
import time
from typing import Any, Callable, Optional, Set, Type, TypeVar

from stackemic.core.contracts.changes import RowChange
from stackemic.plugins.sdk import (
    ChangeHook,
    ConfiguredPlugin,
    MainProcessState,
    ModelAugmentation,
    PluginContext,
    PluginContribution,
    record_plugin_usage,
)

from .backend import CacheBackend, CacheEntry, InMemoryCache
from .keys import generate_cache_key

F = TypeVar("F", bound=Callable[..., Any])


def cached(
    ttl: Optional[float] = None,
    key: Optional[str] = None,
    tags: Optional[Set[str]] = None,
    prefix: str = "stackemic",
    condition: Optional[Callable[..., bool]] = None,
    cache: Any | None = None,
) -> Callable[[F], F]:
    """Decorator to cache function results through a configured Cache instance."""

    tag_set = tags or set()

    def decorator(func: F) -> F:
        @functools.wraps(func)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            effective_cache = _effective_cache(cache)
            backend = effective_cache.get_backend() if effective_cache is not None else None
            if backend is None:
                return func(*args, **kwargs)

            cache_key = generate_cache_key(prefix, func, args, kwargs, key)
            entry = backend.get(cache_key)
            if entry is not None:
                return entry.value

            result = func(*args, **kwargs)
            if condition is not None and not condition(result):
                return result

            backend.set(
                cache_key,
                CacheEntry(
                    value=result,
                    created_at=time.time(),
                    ttl=ttl,
                    tags=tag_set.copy(),
                ),
            )
            return result

        wrapper._cache_config = {  # type: ignore[attr-defined]
            "ttl": ttl,
            "key": key,
            "tags": tag_set,
            "prefix": prefix,
        }

        def preflight_lookup(
            payload: dict[str, Any], *, ownership: Any | None = None
        ) -> tuple[bool, Any]:
            effective_cache = _effective_cache(cache)
            backend = effective_cache.get_backend() if effective_cache is not None else None
            if backend is None:
                return False, None
            cache_key = generate_cache_key(
                prefix,
                func,
                (object(),),
                payload,
                key,
                ownership=ownership,
            )
            entry = backend.get(cache_key)
            return (entry is not None, entry.value if entry is not None else None)

        wrapper._stackemic_preflight_cache_lookup = preflight_lookup  # type: ignore[attr-defined]
        record_plugin_usage(
            wrapper,
            plugin="cache",
            kind="cached",
            source_location=(
                f"{getattr(func, '__module__', '<unknown>')}:"
                f"{getattr(func, '__qualname__', getattr(func, '__name__', '<unknown>'))}"
            ),
        )
        return wrapper  # type: ignore[return-value]

    return decorator


class Cache(ConfiguredPlugin, name="cache", frozen=False):
    """Plugin class for configuring and managing cache behavior."""

    __stackemic_shared_option_names__ = ("backend",)

    backend: Optional[CacheBackend] = None
    enabled: bool = True
    invalidate_on_change: bool = True

    def get_backend(self) -> Optional[CacheBackend]:
        if not self.enabled:
            return None
        return self.backend

    def is_enabled(self) -> bool:
        return self.enabled and self.backend is not None

    def is_ready(self) -> bool:
        return self.is_enabled()

    def disable(self) -> None:
        self.enabled = False

    def enable(self) -> None:
        self.enabled = True

    def reset(self) -> None:
        self.backend = None
        self.enabled = True

    def cached(
        self,
        ttl: Optional[float] = None,
        key: Optional[str] = None,
        tags: Optional[Set[str]] = None,
        prefix: str = "stackemic",
        condition: Optional[Callable[..., bool]] = None,
    ) -> Callable[[F], F]:
        return cached(
            ttl=ttl,
            key=key,
            tags=tags,
            prefix=prefix,
            condition=condition,
            cache=self,
        )

    def _apply_to_model(self, model_class: Type) -> Type:
        if not hasattr(model_class, "invalidate_cache"):

            def _invalidate_cache(
                model_cls: Any,
                *,
                keys: Optional[list[str]] = None,
                tags: Optional[Set[str]] = None,
            ) -> int:
                backend = self.get_backend()
                if backend is None:
                    return 0

                count = 0
                if keys:
                    for cache_key in keys:
                        if backend.delete(cache_key):
                            count += 1
                if tags:
                    count += backend.invalidate_tags(tags)
                return count

            model_class.invalidate_cache = classmethod(_invalidate_cache)

        if not hasattr(model_class, "clear_cache"):

            def _clear_cache(_model_cls: Any) -> None:
                backend = self.get_backend()
                if backend is not None:
                    backend.clear()

            model_class.clear_cache = classmethod(_clear_cache)

        if not hasattr(model_class, "get_cache_stats"):

            def _get_cache_stats(_model_cls: Any) -> dict[str, Any]:
                backend = self.get_backend()
                if backend is None:
                    return {"enabled": False}

                stats: dict[str, Any] = {
                    "enabled": True,
                    "backend": getattr(backend, "backend_name", type(backend).__name__),
                }
                size, keys = getattr(backend, "size", None), getattr(backend, "keys", None)
                if callable(size) and callable(keys):
                    stats["size"] = size()
                    stats["keys"] = keys()
                return stats

            model_class.get_cache_stats = classmethod(_get_cache_stats)

        model_class._cache_plugin = True
        return model_class

    def _invalidate_table(self, change: RowChange) -> None:
        backend = self.get_backend()
        if backend is not None:
            backend.invalidate_tags({change.table})

    def _replace_backend(self, backend: CacheBackend) -> None:
        self.backend = backend

    def build(self, _ctx: PluginContext) -> PluginContribution:
        states: tuple[MainProcessState, ...] = ()
        if isinstance(self.backend, InMemoryCache):
            states = (
                MainProcessState("cache.backend", lambda: self.backend, self._replace_backend),
            )
        return PluginContribution(
            main_process_state=states,
            model_augmentations=(
                ModelAugmentation(name=self.name, apply=lambda model: self._apply_to_model(model)),
            ),
            on_change=(
                (ChangeHook(run=self._invalidate_table),) if self.invalidate_on_change else ()
            ),
        )


def _effective_cache(configured: "Cache | None") -> "Cache | None":
    """Resolve cache through current app scope; inactive providers fail open to uncached work."""
    try:
        from stackemic.core.context.endpoint import get_current_endpoint_context

        context = get_current_endpoint_context()
        app = getattr(context, "app", None) if context is not None else None
    except Exception:
        app = None
    if app is None:
        return configured
    route_spec = getattr(context, "route_spec", None)
    scope_id = str(getattr(route_spec, "stack_scope_id", "") or "") or None
    application_id = str(getattr(route_spec, "application_id", "") or "root")
    manager = getattr(app, "_plugin_manager", None)
    selected = (
        manager.get_plugin("cache", scope_id=scope_id, application_id=application_id)
        if manager is not None and callable(getattr(manager, "get_plugin", None))
        else None
    )
    if not isinstance(selected, Cache) or not selected.is_ready():
        return None
    return selected


__all__ = ["Cache", "cached"]
