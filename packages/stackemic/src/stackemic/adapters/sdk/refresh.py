"""Adapter-side contract for refreshing a Factory's surfaces in a running application."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol


@dataclass(frozen=True)
class FactoryRoutes:
    """The routes one declared Factory generates in the application's current revision.

    ``key`` is the Factory's ``module.qualname`` and ``name`` its class name; endpoint
    selection accepts either before ``.*``.
    """

    key: str
    name: str
    refreshable: bool
    route_ids: frozenset[str]


@dataclass(frozen=True)
class FactoryRefreshChange:
    factory: str
    revision: int
    fingerprint: str
    config: Any
    routes: tuple[Any, ...]
    factory_route_ids: frozenset[str]
    previous_factory_route_ids: frozenset[str]
    added: tuple[str, ...]
    removed: tuple[str, ...]
    updated: tuple[str, ...]

    @property
    def touched(self) -> frozenset[str]:
        return frozenset((*self.added, *self.removed, *self.updated))


class PreparedAdapterRefresh(Protocol):
    def commit(self) -> None: ...

    async def announce(self) -> None: ...

    def discard(self) -> None: ...


class _NoAdapterRefresh:
    def commit(self) -> None:
        return None

    async def announce(self) -> None:
        return None

    def discard(self) -> None:
        return None


NO_ADAPTER_REFRESH: PreparedAdapterRefresh = _NoAdapterRefresh()
