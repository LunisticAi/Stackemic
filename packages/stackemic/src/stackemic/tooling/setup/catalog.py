"""Static catalog of the adapters and plugins that setup can add to the global CLI, and packs.

Every entry is a distribution of the same Stackemic release. An adapter publishes the
application through a transport or a backend (HTTP, MCP, CLI, vectors); a plugin adds
behavior to the application. The plugins and the Orbits of the base ``stackemic`` distribution
are always installed: ``INCLUDED_PLUGINS`` and ``INCLUDED_ORBITS`` list them so that setup shows
them, but they are never a choice. An Orbit works when the application passes it. A pack is a named group of adapters and plugins for one kind of application.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Literal

Kind = Literal["adapter", "plugin", "orbit"]


@dataclass(frozen=True)
class Extension:
    id: str
    distribution: str
    summary: str
    kind: Kind


@dataclass(frozen=True)
class Pack:
    id: str
    label: str
    adapters: tuple[str, ...]
    plugins: tuple[str, ...] = ()
    recommended: bool = False

    @property
    def contents(self) -> tuple[str, ...]:
        return (*self.adapters, *self.plugins)


EXTENSIONS: tuple[Extension, ...] = (
    Extension("starlette", "stackemic-starlette", "Starlette HTTP adapter", "adapter"),
    Extension("fastapi", "stackemic-fastapi", "FastAPI HTTP adapter", "adapter"),
    Extension("cli", "stackemic-cli", "CLI adapter", "adapter"),
    Extension("fastmcp", "stackemic-fastmcp", "FastMCP adapter", "adapter"),
    Extension("swagger", "stackemic-swagger", "Swagger UI adapter", "adapter"),
    Extension("webmcp", "stackemic-webmcp", "WebMCP client-surface integration", "adapter"),
    Extension("lancedb", "stackemic-lancedb", "LanceDB vector backend", "adapter"),
    Extension("sqlite-vectors", "stackemic-sqlite-vectors", "SQLite vector backend", "adapter"),
    Extension("iroh", "stackemic-iroh", "iroh peer-to-peer transport", "adapter"),
    Extension("auth", "stackemic-auth", "Authentication plugin", "plugin"),
    Extension("caching", "stackemic-caching", "Caching plugin", "plugin"),
    Extension(
        "idempotency", "stackemic-idempotency", "Durable request idempotency plugin", "plugin"
    ),
    Extension("telemetry", "stackemic-telemetry", "OpenTelemetry plugin", "plugin"),
)
# Dependencies of the base ``stackemic`` distribution: always installed, shown, never chosen.
INCLUDED_PLUGINS: tuple[Extension, ...] = (
    Extension("audit", "stackemic-audit", "Audit plugin", "plugin"),
    Extension("events", "stackemic-events", "Events plugin", "plugin"),
    Extension("logging", "stackemic-logging", "Request logging plugin", "plugin"),
    Extension("middleware", "stackemic-middleware", "Middleware plugin", "plugin"),
    Extension("ratelimit", "stackemic-ratelimit", "Rate limiting plugin", "plugin"),
    Extension("soft-delete", "stackemic-soft-delete", "Soft delete plugin", "plugin"),
    Extension(
        "timestamps", "stackemic-timestamps", "Timestamp model augmentation plugin", "plugin"
    ),
)
INCLUDED_IDS = ", ".join(item.id for item in INCLUDED_PLUGINS)
INCLUDED_ORBITS: tuple[Extension, ...] = (
    Extension("commands", "stackemic-commands", "Run programs under one policy", "orbit"),
    Extension("files", "stackemic-files", "List the files of a workspace", "orbit"),
    Extension("git", "stackemic-git", "Work with a Git repository", "orbit"),
    Extension("projects", "stackemic-projects", "Find the projects of a workspace", "orbit"),
)
INCLUDED_ORBIT_IDS = ", ".join(item.id for item in INCLUDED_ORBITS)
ADAPTERS = tuple(item for item in EXTENSIONS if item.kind == "adapter")
PLUGINS = tuple(item for item in EXTENSIONS if item.kind == "plugin")

PACKS: tuple[Pack, ...] = (
    Pack("web-api", "Web API", ("starlette", "swagger"), recommended=True),
    Pack("agents", "Agents", ("fastmcp", "webmcp"), recommended=True),
    Pack("terminal", "Terminal", ("cli",), recommended=True),
    Pack("fastapi", "FastAPI", ("fastapi", "swagger")),
    Pack("search", "Search", ("lancedb",)),
    Pack("security", "Security", (), ("auth", "idempotency")),
    Pack("operations", "Operations", (), ("caching", "telemetry")),
    Pack("peer-network", "Peer network", ("iroh",)),
)
RECOMMENDED_PACKS = tuple(pack.id for pack in PACKS if pack.recommended)

_BY_ID = {item.id: item for item in EXTENSIONS}
_BY_DISTRIBUTION = {item.distribution: item for item in EXTENSIONS}
_PACKS = {pack.id: pack for pack in PACKS}


def extension(identifier: str) -> Extension:
    """Return an adapter or a plugin by id or distribution name."""
    found = _BY_ID.get(identifier) or _BY_DISTRIBUTION.get(identifier)
    if found is None:
        raise KeyError(identifier)
    return found


def extension_for_distribution(distribution: str) -> Extension | None:
    return _BY_DISTRIBUTION.get(distribution)


def split(identifiers: Iterable[str]) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Adapters and plugins among ``identifiers``, each in catalog order."""
    wanted = set(identifiers)
    return (
        tuple(item.id for item in ADAPTERS if item.id in wanted),
        tuple(item.id for item in PLUGINS if item.id in wanted),
    )


def pack_contents(pack_ids: Iterable[str]) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Adapters and plugins of the packs, without duplicates."""
    return split(name for pack_id in pack_ids for name in _PACKS[pack_id].contents)


def packs_within(identifiers: Iterable[str]) -> tuple[str, ...]:
    """The packs whose whole contents are in ``identifiers``."""
    present = set(identifiers)
    return tuple(pack.id for pack in PACKS if set(pack.contents) <= present)


def apply_packs(
    current: Iterable[str], before: Iterable[str], chosen: Iterable[str]
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Adapters and plugins after the pack step.

    ``before`` are the packs shown as selected and ``chosen`` the packs selected now. A
    deselected pack removes its contents; a selected pack adds them; everything else in
    ``current`` stays, so an installed extension outside any pack is kept.
    """
    chosen = set(chosen)
    removed = {name for pack_id in set(before) - chosen for name in _PACKS[pack_id].contents}
    kept = set(current) - removed
    added = {name for pack_id in chosen for name in _PACKS[pack_id].contents}
    return split(kept | added)


__all__ = [
    "ADAPTERS",
    "EXTENSIONS",
    "INCLUDED_IDS",
    "INCLUDED_ORBITS",
    "INCLUDED_ORBIT_IDS",
    "INCLUDED_PLUGINS",
    "PACKS",
    "PLUGINS",
    "RECOMMENDED_PACKS",
    "Extension",
    "Kind",
    "Pack",
    "apply_packs",
    "extension",
    "extension_for_distribution",
    "pack_contents",
    "packs_within",
    "split",
]
