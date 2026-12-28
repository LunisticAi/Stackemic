"""Ownership records of declarations that a plugin provides."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping


@dataclass(frozen=True)
class PluginUsage:
    """Authored declaration owned by a plugin provider."""

    plugin: str
    kind: str
    scope: str = "app"
    source_location: str = "<unknown>"
    owner: str | None = None
    details: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        for field_name in ("plugin", "kind", "scope", "source_location"):
            if not str(getattr(self, field_name) or "").strip():
                raise ValueError(f"PluginUsage.{field_name} must be non-empty.")
        object.__setattr__(self, "plugin", str(self.plugin).strip())
        object.__setattr__(self, "kind", str(self.kind).strip())
        object.__setattr__(self, "scope", str(self.scope).strip())
        object.__setattr__(self, "source_location", str(self.source_location).strip())
        object.__setattr__(self, "details", dict(self.details))


def record_plugin_usage(
    target: Any,
    *,
    plugin: str,
    kind: str,
    scope: str = "app",
    source_location: str | None = None,
    owner: str | None = None,
    details: Mapping[str, Any] | None = None,
) -> Any:
    """Attach an ownership record without requiring plugin construction."""
    usage = PluginUsage(
        plugin=plugin,
        kind=kind,
        scope=scope,
        source_location=source_location or _source_location(target),
        owner=owner,
        details=details or {},
    )
    usages = list(getattr(target, "_stackemic_plugin_usages", ()) or ())
    usages.append(usage)
    setattr(target, "_stackemic_plugin_usages", tuple(usages))
    return target


def _source_location(target: Any) -> str:
    module = str(getattr(target, "__module__", "") or "")
    qualname = str(getattr(target, "__qualname__", getattr(target, "__name__", "")) or "")
    return ":".join(part for part in (module, qualname) if part) or "<unknown>"


__all__ = ["PluginUsage", "record_plugin_usage"]
