"""The pools that ``workers.py`` declares, and the routes that each one runs."""

from __future__ import annotations

import contextlib
import logging
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from types import MappingProxyType, SimpleNamespace
from typing import Any

from stackemic.adapters.sdk.endpoint_definitions import resolve_endpoint_definitions
from stackemic.adapters.sdk.endpoint_types import EndpointSelection
from stackemic.adapters.sdk.routes import is_websocket_route
from stackemic.runtime.serve.execution.resilience import resolve_route_resilience

_LOGGER = logging.getLogger("stackemic.runtime.workers")
_INTERFACE = "workers"
# Services that run only in the main process, by their autostart names.
_MAIN_PROCESS_SERVICES = frozenset({"watchers", "route_watcher", "network"})


@dataclass(frozen=True)
class PoolSpec:
    """One declared pool."""

    name: str
    endpoints: Any
    processes: int
    queue_limit: int
    start_timeout_seconds: float


@dataclass(frozen=True)
class MainOnlyRoute:
    """A route that a selector names and that stays in the main process."""

    route_id: str
    pool: str
    reason: str


@dataclass(frozen=True)
class ResolvedPools:
    by_route: Mapping[str, str]
    main_only: tuple[MainOnlyRoute, ...]


class Workers:
    """The worker pools of one application, available as ``api.workers``.

    Experimental: the interface can change in any release.
    """

    def __init__(self, application: Any) -> None:
        self._application = application
        self._pools: dict[str, PoolSpec] = {}
        self._declaring_open = False
        self._resolved: ResolvedPools | None = None
        self._running: Any = None

    async def start(self) -> None:
        """Start the processes of the resolved pools."""

        from .pool import WorkerPools
        from .source import application_source

        if self._resolved is None:
            return
        source = application_source(self._application)
        assert source is not None
        pools = WorkerPools(self.declared, self._resolved, source, self._application)
        await pools.start()
        self._running = pools

    async def stop(self) -> None:
        pools, self._running = self._running, None
        if pools is not None:
            await pools.stop()

    def pool_for(self, route_id: str) -> Any:
        """Return the running pool of a route, or ``None``."""

        return None if self._running is None else self._running.pool_for(route_id)

    def snapshot(self) -> dict[str, Any]:
        return {} if self._running is None else self._running.snapshot()

    def describe(self) -> dict[str, Any] | None:
        """The resolved pools for the startup report, or ``None`` without pools."""

        if self._resolved is None:
            return None
        names = list(self._resolved.by_route.values())
        return {
            "running": self._running is not None,
            "pools": [
                {
                    "name": pool.name,
                    "processes": pool.processes,
                    "endpoints": names.count(pool.name),
                }
                for pool in self.declared
            ],
            "main_only": [route.route_id for route in self._resolved.main_only],
            "streams": [pool.name for pool in self.declared if self._streams_fill(pool)],
        }

    def _streams_fill(self, pool: PoolSpec) -> bool:
        """Return whether open streams can hold every process of a pool."""

        assert self._resolved is not None
        open_streams = 0
        for route in self._application.config.iter_routes():
            if not route.stream or self._resolved.by_route.get(route.id) != pool.name:
                continue
            bindings = self._application._executor.bindings_for(route)
            limit = resolve_route_resilience(
                bindings.policy_engine,
                route,
                request_timeout_seconds=float(bindings.request_timeout_seconds),
            ).max_concurrency
            if limit is None:
                return True
            open_streams += limit
        return open_streams >= pool.processes

    def rebind(self) -> None:
        """Resolve the selectors again after the routes changed."""

        if self._resolved is None:
            return
        self._resolved = self._select(starting=False)
        if self._running is not None:
            self._running.rebind(self._resolved)

    @property
    def declared(self) -> tuple[PoolSpec, ...]:
        return tuple(self._pools.values())

    def pool(
        self,
        name: str,
        *,
        endpoints: EndpointSelection[Any],
        processes: int,
        queue_limit: int = 64,
        start_timeout_seconds: float = 60.0,
    ) -> None:
        """Run the selected endpoints in ``processes`` worker processes.

        Call it in ``workers.py`` next to ``app.py``.
        """

        if not self._declaring_open:
            raise RuntimeError("Declare pools in workers.py next to app.py.")
        if not isinstance(name, str) or not name:
            raise ValueError("A worker pool needs a non-empty name.")
        if name in self._pools:
            raise ValueError(f"Worker pool '{name}' is declared twice.")
        if isinstance(processes, bool) or not isinstance(processes, int) or processes < 1:
            raise ValueError(f"Worker pool '{name}': processes must be at least 1.")
        if isinstance(queue_limit, bool) or not isinstance(queue_limit, int) or queue_limit < 0:
            raise ValueError(f"Worker pool '{name}': queue_limit must be 0 or more.")
        if not start_timeout_seconds > 0:
            raise ValueError(f"Worker pool '{name}': start_timeout_seconds must be positive.")
        self._pools[name] = PoolSpec(
            name, endpoints, processes, queue_limit, float(start_timeout_seconds)
        )

    @contextlib.contextmanager
    def declaring(self) -> Iterator[None]:
        """Accept ``pool()`` calls while Stackemic loads ``workers.py``."""

        self._pools.clear()
        self._declaring_open = True
        try:
            yield
        except BaseException:
            self._pools.clear()
            raise
        finally:
            self._declaring_open = False

    def resolve(self) -> ResolvedPools:
        """Name the pool of each route, or raise for a wrong declaration."""

        self._resolved = self._select(starting=True)
        return self._resolved

    def _refreshed_selection(self, context: Any, pool: PoolSpec, endpoints: Any) -> tuple[Any, ...]:
        """Select what still exists: a refresh can remove an endpoint that ``workers.py`` names."""

        entries = [endpoints] if isinstance(endpoints, (str, Mapping)) else list(endpoints)
        selected: dict[str, Any] = {}
        for entry in entries:
            try:
                items = self._resolve(context, pool, entry)
            except ValueError as exc:
                _LOGGER.warning(
                    "Worker pool '%s' has no endpoint for %r after a Factory refresh: %s",
                    pool.name,
                    entry,
                    exc,
                )
                continue
            selected.update((item.route.id, item) for item in items)
        return tuple(selected.values())

    def _select(self, *, starting: bool) -> ResolvedPools:
        select = self._resolve if starting else self._refreshed_selection
        application = self._application
        context = SimpleNamespace(
            routes=tuple(application.config.iter_routes()),
            config=application.config,
            factories=application.factories.routes(),
        )
        by_route: dict[str, str] = {}
        main_only: list[MainOnlyRoute] = []
        owners: dict[str, str] = {}
        for pool in self._pools.values():
            selected = select(context, pool, pool.endpoints)
            exact = self._exact_route_ids(context, pool) if starting else frozenset()
            runnable = 0
            for item in selected:
                route_id = item.route.id
                if item.definition:
                    raise ValueError(
                        f"Worker pool '{pool.name}': endpoint '{route_id}' accepts no options."
                    )
                if route_id in owners and not starting:
                    _LOGGER.warning(
                        "Endpoint '%s' of a Factory refresh matches the worker pools '%s' and "
                        "'%s'; it runs in the first one.",
                        route_id,
                        owners[route_id],
                        pool.name,
                    )
                    continue
                if route_id in owners:
                    raise ValueError(
                        f"Endpoint '{route_id}' is in worker pool '{owners[route_id]}' "
                        f"and in '{pool.name}'."
                    )
                owners[route_id] = pool.name
                reason = _main_process_reason(item.route)
                if reason is None:
                    by_route[route_id] = pool.name
                    runnable += 1
                elif route_id in exact:
                    raise ValueError(
                        f"Worker pool '{pool.name}': endpoint '{route_id}' {reason}, "
                        "so it runs only in the main process."
                    )
                else:
                    main_only.append(MainOnlyRoute(route_id, pool.name, reason))
            if not runnable and starting:
                raise ValueError(
                    f"Worker pool '{pool.name}' selects no endpoint that can run in a worker."
                )
        return ResolvedPools(MappingProxyType(by_route), tuple(main_only))

    def _resolve(self, context: Any, pool: PoolSpec, endpoints: Any) -> tuple[Any, ...]:
        return resolve_endpoint_definitions(
            context,
            endpoints,
            interface=_INTERFACE,
            surface_name=pool.name,
            include_http_only_routes=True,
        )

    def _exact_route_ids(self, context: Any, pool: PoolSpec) -> frozenset[str]:
        endpoints = pool.endpoints
        if isinstance(endpoints, (str, Mapping)):
            endpoints = [endpoints] if isinstance(endpoints, str) else list(endpoints)
        selectors = [
            selector
            for entry in endpoints or ()
            for selector in ([entry] if isinstance(entry, str) else entry)
            if selector != "*" and not selector.endswith(".*")
        ]
        return frozenset(
            item.route.id
            for selector in selectors
            for item in self._resolve(context, pool, selector)
        )


def _main_process_reason(route: Any) -> str | None:
    if is_websocket_route(route):
        return "is a WebSocket route"
    if route.watchers:
        return "declares file watchers"
    services = _MAIN_PROCESS_SERVICES.intersection(route.autostart or ())
    if services:
        return f"starts '{sorted(services)[0]}'"
    return None


__all__ = ["MainOnlyRoute", "PoolSpec", "ResolvedPools", "Workers"]
