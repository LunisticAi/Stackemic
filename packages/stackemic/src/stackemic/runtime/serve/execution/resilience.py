"""Application-owned route timeout and concurrency enforcement."""

from __future__ import annotations

import threading
import time
from collections import deque
from dataclasses import dataclass
from typing import Any, Mapping

import anyio

from stackemic.core.errors import ConcurrencyLimitError, RequestTimeoutError


@dataclass(frozen=True)
class RouteResilience:
    timeout_seconds: float
    max_concurrency: int | None = None


def resolve_route_resilience(
    policy_engine: Any,
    route_spec: Any,
    *,
    request_timeout_seconds: float,
    policy_overrides: Mapping[str, Any] | None = None,
) -> RouteResilience:
    """Return the deadline and bulkhead of one route.

    A route ``resilience.timeout_seconds`` replaces the application
    ``request_timeout_seconds``: it can be shorter or longer.
    """
    policies = policy_engine.resolved_policies(
        route_spec, dict(policy_overrides) if policy_overrides else None
    )
    config = policies.get("resilience")
    if not isinstance(config, Mapping) or not bool(config.get("enabled", True)):
        return RouteResilience(timeout_seconds=float(request_timeout_seconds))

    route_timeout = config.get("timeout_seconds")
    timeout = float(request_timeout_seconds) if route_timeout is None else float(route_timeout)
    concurrency = config.get("max_concurrency")
    return RouteResilience(
        timeout_seconds=timeout,
        max_concurrency=int(concurrency) if concurrency is not None else None,
    )


@dataclass
class _Waiter:
    event: threading.Event
    granted: bool = False
    cancelled: bool = False


class _Bulkhead:
    def __init__(self, capacity: int) -> None:
        self.capacity = capacity
        self.active = 0
        self._lock = threading.Lock()
        self._waiters: deque[_Waiter] = deque()

    async def acquire(self, timeout_seconds: float, route_id: str) -> _BulkheadLease:
        waiter: _Waiter | None = None
        with self._lock:
            if self.active < self.capacity:
                self.active += 1
                return _BulkheadLease(self)
            waiter = _Waiter(threading.Event())
            self._waiters.append(waiter)

        try:
            with anyio.fail_after(timeout_seconds):
                await anyio.to_thread.run_sync(
                    waiter.event.wait,
                    abandon_on_cancel=True,
                )
        except TimeoutError as exc:
            self._cancel(waiter)
            raise ConcurrencyLimitError(
                "Route concurrency capacity was not available before the request deadline",
                details={"route_id": route_id, "max_concurrency": self.capacity},
            ) from exc
        except BaseException:
            self._cancel(waiter)
            raise
        return _BulkheadLease(self)

    def release(self) -> None:
        with self._lock:
            self.active -= 1
            self._grant_next_locked()

    def _cancel(self, waiter: _Waiter) -> None:
        with self._lock:
            if waiter.granted:
                self.active -= 1
                self._grant_next_locked()
            else:
                waiter.cancelled = True
            waiter.event.set()

    def _grant_next_locked(self) -> None:
        while self._waiters:
            waiter = self._waiters.popleft()
            if waiter.cancelled:
                continue
            waiter.granted = True
            self.active += 1
            waiter.event.set()
            return


class _BulkheadLease:
    def __init__(self, bulkhead: _Bulkhead | None) -> None:
        self._bulkhead = bulkhead
        self._released = False

    def release(self) -> None:
        if self._released:
            return
        self._released = True
        if self._bulkhead is not None:
            self._bulkhead.release()


class RouteResilienceController:
    """Shares route bulkheads across every adapter and in-process dispatch."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._bulkheads: dict[tuple[str, str, str], _Bulkhead] = {}

    async def acquire(
        self,
        route_id: str,
        *,
        project_key: str = "root",
        application_id: str = "root",
        max_concurrency: int | None,
        deadline: float,
    ) -> _BulkheadLease:
        if max_concurrency is None:
            return _BulkheadLease(None)
        bulkhead = self._bulkhead(
            route_id,
            max_concurrency,
            project_key=project_key,
            application_id=application_id,
        )
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise RequestTimeoutError(
                "Request deadline passed before route concurrency was acquired",
                details={"route_id": route_id},
            )
        return await bulkhead.acquire(remaining, route_id)

    def forget(self, route_ids: frozenset[str]) -> None:
        with self._lock:
            for key in [key for key in self._bulkheads if key[2] in route_ids]:
                del self._bulkheads[key]

    def _bulkhead(
        self,
        route_id: str,
        capacity: int,
        *,
        project_key: str,
        application_id: str,
    ) -> _Bulkhead:
        key = (str(project_key or "root"), str(application_id or "root"), route_id)
        with self._lock:
            bulkhead = self._bulkheads.get(key)
            if bulkhead is None:
                bulkhead = _Bulkhead(capacity)
                self._bulkheads[key] = bulkhead
            elif bulkhead.capacity != capacity:
                raise RuntimeError(f"Route {route_id!r} has conflicting max_concurrency values")
            return bulkhead


__all__ = [
    "RouteResilience",
    "RouteResilienceController",
    "resolve_route_resilience",
]
