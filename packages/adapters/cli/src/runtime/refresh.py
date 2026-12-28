"""The prepared CLI side of a Factory refresh: every application swaps in one commit."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class BuiltApplication:
    """One Typer application built from its authored definition, not yet published."""

    app: Any
    mappings: tuple[Any, ...]
    invokable: tuple[Any, ...]
    native_commands: tuple[Any, ...]


class TyperRefresh:
    """Moves every authored Typer application to the new graph, keeping each object."""

    def __init__(
        self,
        registry: Any,
        ctx: Any,
        built: Mapping[str, BuiltApplication],
        rows: Mapping[str, tuple[Any, ...]],
    ) -> None:
        self._registry = registry
        self._ctx = ctx
        self._built = dict(built)
        self._rows = dict(rows)

    def commit(self) -> None:
        registry = self._registry
        bundle = registry._bundle
        for name, built in self._built.items():
            target = registry._applications[name]
            target.__dict__.clear()
            target.__dict__.update(built.app.__dict__)
            bundle.application_mappings[name] = built.mappings
            bundle.application_native_commands[name] = built.native_commands
            if name == registry._default_name:
                bundle.mappings = built.mappings
            registry._install_projection_rows(name, self._rows[name])
        bundle.routes = self._ctx.routes
        bundle.ctx = self._ctx
        registry._ctx = self._ctx

    async def announce(self) -> None:
        return None

    def discard(self) -> None:
        return None
