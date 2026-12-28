"""Public contracts for installed plugin discovery and declaration ownership."""

from __future__ import annotations

import inspect
from dataclasses import dataclass, field
from importlib import metadata
from typing import Any, Callable, Iterable, Literal, Mapping, cast

from stackemic.core.contracts.plugin_usage import record_plugin_usage
from stackemic.packaging.entry_points import PLUGINS_ENTRY_POINT_GROUP

from .context import PluginScope
from .plugin import Plugin
from .testing import is_plugin_instance

PLUGIN_ENTRY_POINT_GROUP = PLUGINS_ENTRY_POINT_GROUP
PluginStateStatus = Literal[
    "installed",
    "selected",
    "disabled",
    "configuration-required",
    "ready",
    "failed",
]


class PluginConfigurationError(ValueError):
    """Invalid object-based plugin selection."""


@dataclass(frozen=True)
class PluginProviderMetadata:
    """Distribution provenance and stable identity for one provider."""

    identity: str
    entry_point: str
    distribution: str | None = None
    version: str | None = None
    scopes: tuple[str, ...] = ("app", "stack")
    reason: str = ""

    def __post_init__(self) -> None:
        identity = str(self.identity or "").strip()
        entry_point = str(self.entry_point or "").strip()
        if not identity or not entry_point:
            raise ValueError("Plugin provider identity and entry_point must be non-empty.")
        if not self.scopes or any(scope not in {"app", "stack"} for scope in self.scopes):
            raise ValueError("Plugin provider scopes must contain only 'app' or 'stack'.")
        object.__setattr__(self, "identity", identity)
        object.__setattr__(self, "entry_point", entry_point)


@dataclass(frozen=True)
class PluginProvider:
    """Fresh-object factory loaded from ``stackemic.plugins``."""

    metadata: PluginProviderMetadata
    factory: Callable[..., Any]
    _last_created: Plugin | None = field(default=None, compare=False, repr=False)
    _created_objects: tuple[Plugin, ...] = field(default=(), compare=False, repr=False)

    def create(self) -> Plugin | None:
        """Create one fresh default object, or return ``None`` if configuration is required."""
        if not callable(self.factory):
            raise TypeError(
                f"Plugin provider '{self.metadata.entry_point}' is not callable "
                f"({type(self.factory).__name__})."
            )
        option_fields = getattr(self.factory, "__option_fields__", ())
        if bool(getattr(self.factory, "__stackemic_provider_requires_configuration__", False)):
            return None
        if any(bool(getattr(field, "required", False)) for field in option_fields):
            return None
        try:
            signature = inspect.signature(self.factory)
        except (TypeError, ValueError):
            signature = None
        if signature is not None:
            required = [
                parameter
                for parameter in signature.parameters.values()
                if parameter.default is inspect.Parameter.empty
                and parameter.kind
                in (
                    inspect.Parameter.POSITIONAL_ONLY,
                    inspect.Parameter.POSITIONAL_OR_KEYWORD,
                    inspect.Parameter.KEYWORD_ONLY,
                )
            ]
            if required:
                return None
        candidate = self.factory()
        if not is_plugin_instance(candidate):
            raise TypeError(
                f"Plugin provider '{self.metadata.entry_point}' returned "
                f"{type(candidate).__name__}, not a Plugin instance."
            )
        if plugin_identity(candidate) != self.metadata.identity:
            raise PluginConfigurationError(
                f"Plugin provider '{self.metadata.entry_point}' resolved identity "
                f"'{plugin_identity(candidate)}', expected '{self.metadata.identity}'."
            )
        if any(candidate is created for created in self._created_objects):
            raise TypeError(
                f"Plugin provider '{self.metadata.entry_point}' returned a singleton plugin "
                "object; providers must create a fresh object for each application."
            )
        object.__setattr__(self, "_last_created", candidate)
        object.__setattr__(self, "_created_objects", (*self._created_objects, candidate))
        return cast(Plugin, candidate)


@dataclass(frozen=True)
class PluginState:
    """Observed provider state for one application scope."""

    identity: str
    scope: PluginScope
    status: PluginStateStatus
    source: Literal["installed", "explicit", "disabled"]
    plugin: Plugin | None = None
    distribution: str | None = None
    entry_point: str | None = None
    reason: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "identity": self.identity,
            "scope": {
                "kind": self.scope.kind,
                "id": self.scope.id,
                "name": self.scope.name,
                "stack_name": self.scope.stack_name,
            },
            "status": self.status,
            "source": self.source,
            "distribution": self.distribution,
            "entry_point": self.entry_point,
            "reason": self.reason,
            "plugin": type(self.plugin).__name__ if self.plugin is not None else None,
        }


def plugin_identity(plugin: Any) -> str:
    """Return SDK identity; never use Python object identity for selection."""
    identity = str(getattr(plugin, "name", "") or "").strip()
    if not identity:
        raise PluginConfigurationError("Plugin object must expose a non-empty name.")
    return identity


def plugin_provider(
    *,
    identity: str | None = None,
    scopes: tuple[str, ...] = ("app", "stack"),
    reason: str = "",
) -> Callable[[Any], Any]:
    """Declare identity and supported scopes on an installed provider factory.

    Apply this decorator to the callable published through ``stackemic.plugins``.
    The entry-point distribution and name remain authoritative provenance; this
    declaration supplies provider identity, scope support, and optional state
    context without importing the provider during SDK discovery.
    """
    normalized_identity = str(identity or "").strip() or None
    normalized_scopes = tuple(str(scope or "").strip() for scope in scopes)
    if not normalized_scopes or any(scope not in {"app", "stack"} for scope in normalized_scopes):
        raise ValueError("Plugin provider scopes must contain only 'app' or 'stack'.")
    normalized_reason = str(reason or "").strip()

    def decorate(factory: Any) -> Any:
        if not callable(factory):
            raise TypeError("plugin_provider can decorate only callable factories.")
        if normalized_identity is not None:
            setattr(factory, "__stackemic_provider_identity__", normalized_identity)
        setattr(factory, "__stackemic_provider_scopes__", normalized_scopes)
        setattr(factory, "__stackemic_provider_reason__", normalized_reason)
        return factory

    return decorate


def plugin_usage(
    plugin: str,
    *,
    kind: str,
    scope: str = "app",
    owner: str | None = None,
    details: Mapping[str, Any] | None = None,
) -> Callable[[Any], Any]:
    """Decorator recording explicit ownership metadata on a declaration."""

    def decorator(target: Any) -> Any:
        return record_plugin_usage(
            target,
            plugin=plugin,
            kind=kind,
            scope=scope,
            owner=owner,
            details=details,
        )

    return decorator


def _entry_point_distribution(entry_point: Any) -> tuple[str | None, str | None]:
    distribution = getattr(entry_point, "dist", None)
    if distribution is None:
        return None, None
    return (
        str(getattr(distribution, "name", "") or "").strip() or None,
        str(getattr(distribution, "version", "") or "").strip() or None,
    )


def discover_plugin_providers(
    entry_points: Iterable[Any] | None = None,
    *,
    group: str = PLUGIN_ENTRY_POINT_GROUP,
) -> tuple[PluginProvider, ...]:
    """Load and deterministically order installed plugin providers."""
    if entry_points is None:
        try:
            entry_points = metadata.entry_points(group=group)
        except Exception as exc:
            raise RuntimeError(f"Failed to enumerate entry-point group '{group}': {exc}") from exc
    candidates = list(entry_points)
    candidates.sort(
        key=lambda item: (
            str(getattr(item, "name", "") or ""),
            str(getattr(getattr(item, "dist", None), "name", "") or ""),
            str(getattr(item, "value", "") or ""),
        )
    )
    providers: list[PluginProvider] = []
    identities: dict[str, PluginProviderMetadata] = {}
    for entry_point in candidates:
        name = str(getattr(entry_point, "name", "") or "").strip()
        value = str(getattr(entry_point, "value", "") or "").strip()
        distribution, version = _entry_point_distribution(entry_point)
        try:
            loader = entry_point.load()
        except Exception as exc:
            raise ImportError(
                f"Failed to load plugin entry point '{name}' from "
                f"distribution '{distribution or '<unknown>'}': {exc}"
            ) from exc
        identity = str(
            getattr(loader, "__stackemic_provider_identity__", "")
            or getattr(loader, "name", "")
            or name
        ).strip()
        if not identity:
            raise ValueError(f"Plugin entry point '{name}' does not expose a stable identity.")
        scopes = tuple(
            str(scope or "").strip()
            for scope in (getattr(loader, "__stackemic_provider_scopes__", ("app", "stack")) or ())
        )
        reason = str(getattr(loader, "__stackemic_provider_reason__", "") or "").strip()
        provider_metadata = PluginProviderMetadata(
            identity=identity,
            entry_point=name or value,
            distribution=distribution,
            version=version,
            scopes=scopes,
            reason=reason,
        )
        previous = identities.get(identity)
        if previous is not None:
            raise PluginConfigurationError(
                f"Conflicting installed plugin providers for '{identity}': "
                f"{previous.distribution or '<unknown>'} and {distribution or '<unknown>'}."
            )
        identities[identity] = provider_metadata
        if not callable(loader):
            raise TypeError(
                f"Plugin entry point '{name}' from distribution "
                f"'{distribution or '<unknown>'}' must resolve to a factory, "
                f"got {type(loader).__name__}."
            )
        factory = loader
        providers.append(PluginProvider(provider_metadata, factory))
    return tuple(providers)


__all__ = [
    "PLUGIN_ENTRY_POINT_GROUP",
    "PluginConfigurationError",
    "PluginProvider",
    "PluginProviderMetadata",
    "PluginState",
    "PluginStateStatus",
    "discover_plugin_providers",
    "plugin_identity",
    "plugin_provider",
    "plugin_usage",
]
