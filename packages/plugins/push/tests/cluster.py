"""A network of full and light members, each running the push application."""

from __future__ import annotations

import asyncio
from contextlib import AsyncExitStack, asynccontextmanager
from pathlib import Path
from typing import Any

from stackemic import POST, BaseModel, JobsConfig, SchemaManagementConfig, Stack
from stackemic.access import Access
from stackemic.databases import SQLite
from stackemic.mesh import LocalNetwork
from stackemic.plugins.push import Push, push_application
from stackemic.runtime.boot.app.lifespan import build_lifespan_context
from stackemic.runtime.boot.schema_startup import initialize_managed_schema_if_needed

from packages.stackemic.tests.integration._network_helpers import (
    eventually,
    introduce,
    make_app,
    make_network,
    new_network_seed,
    provision,
    state_of,
)
from packages.stackemic.tests.integration.network_support import make_admin

BOOTSTRAP = SchemaManagementConfig(mode="bootstrap")
LIGHT = ("push.register",)


class Sender(Stack(BaseModel)):
    """Root endpoints that call the private methods of the merged push application."""

    @POST("notify")
    def notify(
        self,
        targets: Any,
        payload: Any,
        collapse_key: str,
        idempotency_key: str,
        ttl_seconds: int = 60,
        priority: str = "normal",
    ) -> Any:
        return Push.send(
            self,
            targets,
            payload,
            collapse_key=collapse_key,
            idempotency_key=idempotency_key,
            ttl_seconds=ttl_seconds,
            priority=priority,
        )

    @POST("clear")
    def clear(self, targets: Any, collapse_key: str, idempotency_key: str) -> Any:
        return Push.clear(self, targets, collapse_key=collapse_key, idempotency_key=idempotency_key)


def build_node(tmp_path: Path, name: str, local: LocalNetwork, roles: tuple[str, ...], **options):
    network = make_network(local, roles=roles, **options)
    return make_app(
        tmp_path,
        name,
        network=network,
        stacks=[Sender],
        app_name="pushnet",
        apps=[
            push_application(
                SQLite(str(tmp_path / f"{name}-push.db")),
                mode="dev",
                project_root=tmp_path,
                schema_management=BOOTSTRAP,
            )
        ],
        apps_modes={"push": "merge"},
        jobs=JobsConfig(),
        access=Access(permissions=("client", "runner")),
        policy_defaults={"auth": {"enabled": False, "required": False}},
    )


class PushCluster:
    """Admin ``admin`` and full members hold data; light members hold ``push.register`` only."""

    def __init__(
        self, tmp_path: Path, full: tuple[str, ...] = ("b",), light: tuple[str, ...] = ("c",)
    ):
        self.local = LocalNetwork()
        self.seed = new_network_seed()
        self.apps: dict[str, Any] = {}
        self.contexts: dict[str, Any] = {}
        self.tmp_path = tmp_path
        self.roles: dict[str, tuple[str, ...]] = {}
        self.roles["admin"] = ("admin", "push.admin")
        self.apps["admin"] = build_node(tmp_path, "admin", self.local, self.roles["admin"])
        make_admin(self.apps["admin"], self.seed)
        initialize_managed_schema_if_needed(self.apps["admin"])
        for name in full:
            self.roles[name] = ("runner",)
            self.apps[name] = build_node(tmp_path, name, self.local, self.roles[name])
        for name in light:
            self.roles[name] = LIGHT
            self.apps[name] = build_node(tmp_path, name, self.local, self.roles[name])
        for name, app in self.apps.items():
            if name != "admin":
                provision(app, self.seed, admin_id=self.apps["admin"].network.node_id)
        for app in self.apps.values():
            for other in self.apps.values():
                if other is not app:
                    introduce(app, other)

    def node_id(self, name: str) -> str:
        return self.apps[name].network.node_id

    async def start(self, *names: str) -> None:
        for name in names or tuple(self.apps):
            app = self.apps[name]
            context = build_lifespan_context(app)(app.app)
            await context.__aenter__()
            self.contexts[name] = context

    async def stop(self, *names: str) -> None:
        for name in names or tuple(self.contexts):
            context = self.contexts.pop(name, None)
            if context is not None:
                await context.__aexit__(None, None, None)

    async def restart(self, name: str) -> None:
        """Stop a node and start a new process of it on the same database and keys."""

        await self.stop(name)
        self.apps[name].database_runtime.engine.dispose()
        app = build_node(self.tmp_path, name, self.local, self.roles[name])
        self.apps[name] = app
        for other in self.apps.values():
            if other is not app:
                await asyncio.to_thread(introduce, app, other)
        await self.start(name)

    async def connected(self) -> None:
        await eventually(
            lambda: all(
                state_of(app, other.network.node_id) in ("connected", "alive")
                for name, app in self.apps.items()
                if name in self.contexts
                for other_name, other in self.apps.items()
                if other is not app and other_name in self.contexts
            ),
            timeout=15,
        )

    @asynccontextmanager
    async def started(self):
        async with AsyncExitStack() as stack:
            stack.push_async_callback(self.stop)
            await self.start()
            await self.connected()
            yield self
