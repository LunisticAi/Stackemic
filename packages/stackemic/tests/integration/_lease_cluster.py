"""A network of one admin node and follower nodes, each with a manual lease clock."""

from __future__ import annotations

from typing import Any

from stackemic.mesh import LocalNetwork
from stackemic.runtime.boot.app.lifespan import build_lifespan_context
from stackemic.runtime.boot.schema_startup import initialize_managed_schema_if_needed
from stackemic.runtime.leases.clock import ManualClock

from ._network_helpers import (
    connections_settled,
    introduce,
    make_app,
    make_network,
    new_network_seed,
    provision,
)
from .network_support import make_admin


class Cluster:
    """One admin node and follower nodes of one application, each with a manual lease clock."""

    def __init__(
        self,
        tmp_path,
        followers: tuple[str, ...] = ("b", "c"),
        *,
        roles: dict[str, tuple[str, ...]] | None = None,
        admin_roles: tuple[str, ...] = ("admin",),
        network_options: dict[str, Any] | None = None,
        app_options: dict[str, dict[str, Any]] | None = None,
    ) -> None:
        self.tmp_path = tmp_path
        self.roles = roles or {}
        self.network_options = network_options or {}
        self.app_options = app_options or {}
        self.local = LocalNetwork()
        self.seed = new_network_seed()
        self.grace = 2.0
        self.clocks: dict[str, ManualClock] = {}
        self.apps: dict[str, Any] = {}
        self._build("admin", admin_roles)
        make_admin(self.apps["admin"], self.seed)
        initialize_managed_schema_if_needed(self.apps["admin"])
        for name in followers:
            self._build(name, self.roles.get(name, ("client",)))
            provision(self.apps[name], self.seed, admin_id=self.apps["admin"].network.node_id)
        for app in self.apps.values():
            for other in self.apps.values():
                if other is not app:
                    introduce(app, other)
        self.contexts: dict[str, Any] = {}

    def _build(self, name: str, roles: tuple[str, ...]) -> None:
        app = make_app(
            self.tmp_path,
            name,
            app_name="leases",
            network=make_network(
                self.local, roles=roles, lease_grace_seconds=self.grace, **self.network_options
            ),
            **self.app_options.get(name, {}),
        )
        self.clocks[name] = ManualClock()
        app.network.lease_clock = self.clocks[name]
        self.apps[name] = app

    async def start(self, *names: str) -> None:
        for name in names or tuple(self.apps):
            app = self.apps[name]
            context = build_lifespan_context(app)(app.app)
            await context.__aenter__()
            self.contexts[name] = context
        if not names:
            await connections_settled(*self.apps.values())

    async def stop(self, *names: str) -> None:
        for name in names or tuple(self.contexts):
            context = self.contexts.pop(name, None)
            if context is not None:
                await context.__aexit__(None, None, None)

    async def close(self) -> None:
        await self.stop()
        for app in self.apps.values():
            app.database_runtime.engine.dispose()

    def leases(self, name: str):
        return self.apps[name].leases
