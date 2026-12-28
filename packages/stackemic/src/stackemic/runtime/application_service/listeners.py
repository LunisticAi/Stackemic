"""Runtime-owned public ASGI listeners with launcher leases."""

from __future__ import annotations

import asyncio
import logging
import math
import os
import secrets
import time
import weakref
from dataclasses import dataclass, field
from typing import Any, cast

LEASE_TIMEOUT_ENVIRONMENT_KEY = "STACKEMIC_RUNTIME_ASGI_LEASE_TIMEOUT_SECONDS"
_DEFAULT_LEASE_TIMEOUT_SECONDS = 10.0
_DRAIN_POLL_SECONDS = 0.05
_CLOSE_WAIT_SECONDS = 1.0

logger = logging.getLogger("stackemic.runtime.application_service")


@dataclass
class _Listener:
    server: asyncio.AbstractServer
    record: dict[str, Any]
    leases: dict[str, float] = field(default_factory=dict)
    connections: weakref.WeakSet[asyncio.BaseTransport] = field(default_factory=weakref.WeakSet)

    def open_connections(self) -> list[asyncio.BaseTransport]:
        return [transport for transport in self.connections if not transport.is_closing()]

    def abort_connections(self) -> None:
        for transport in self.open_connections():
            abort = getattr(transport, "abort", None)
            try:
                if callable(abort):
                    abort()
                else:
                    transport.close()
            except RuntimeError:
                # The transport belongs to an event loop that already closed.
                pass

    def describe(self, state: str) -> dict[str, Any]:
        return {
            **self.record,
            "state": state,
            "leases": len(self.leases),
            "open_connections": len(self.open_connections()),
        }


class ASGIListenerManager:
    """Add leased public sockets to the runtime's existing Uvicorn server.

    Lease operations never wait for client connections. A listener without
    leases stops accepting at once and leaves the lease table; its open
    connections drain in a background task for at most one lease timeout and
    are then aborted, so one long-lived stream cannot block the next launcher.
    """

    def __init__(
        self,
        *,
        lease_timeout_seconds: float = _DEFAULT_LEASE_TIMEOUT_SECONDS,
        reap_interval_seconds: float = 1.0,
    ) -> None:
        if lease_timeout_seconds <= 0 or reap_interval_seconds <= 0:
            raise ValueError("ASGI listener lease timings must be positive.")
        self.lease_timeout_seconds = float(lease_timeout_seconds)
        self.reap_interval_seconds = float(reap_interval_seconds)
        self._server: Any | None = None
        self._lock = asyncio.Lock()
        self._listeners: dict[tuple[str, int], _Listener] = {}
        self._lease_keys: dict[str, tuple[str, int]] = {}
        self._reaper_task: asyncio.Task[None] | None = None
        self._drains: dict[asyncio.Task[None], _Listener] = {}

    @classmethod
    def from_environment(cls) -> ASGIListenerManager:
        raw = os.environ.get(LEASE_TIMEOUT_ENVIRONMENT_KEY)
        if raw is None or not raw.strip():
            return cls()
        try:
            lease_timeout = float(raw)
        except ValueError:
            lease_timeout = math.nan
        if not math.isfinite(lease_timeout) or lease_timeout <= 0:
            raise ValueError(
                f"{LEASE_TIMEOUT_ENVIRONMENT_KEY} must be a finite positive number of seconds."
            )
        return cls(lease_timeout_seconds=lease_timeout)

    def attach(self, server: Any) -> None:
        self._server = server

    async def acquire(self, host: str, port: int) -> dict[str, Any]:
        normalized_host = str(host).strip()
        if not normalized_host:
            raise ValueError("ASGI listener host must not be empty.")
        if isinstance(port, bool) or not isinstance(port, int) or not 0 <= port <= 65535:
            raise ValueError("ASGI listener port must be between 0 and 65535.")

        async with self._lock:
            self._start_reaper()
            key = (normalized_host, port)
            listener = self._listeners.get(key)
            if listener is None or not listener.server.is_serving():
                listener = await self._bind_listener(normalized_host, port)
                self._listeners[key] = listener

            lease_id = secrets.token_urlsafe(24)
            listener.leases[lease_id] = time.monotonic() + self.lease_timeout_seconds
            self._lease_keys[lease_id] = key
            return self._lease_payload(listener, lease_id)

    async def heartbeat(self, lease_id: str) -> dict[str, Any]:
        async with self._lock:
            listener = self._listener_for_lease(lease_id)
            listener.leases[lease_id] = time.monotonic() + self.lease_timeout_seconds
            return self._lease_payload(listener, lease_id)

    async def release(self, lease_id: str) -> bool:
        async with self._lock:
            key = self._lease_keys.pop(lease_id, None)
            if key is None:
                return False
            listener = self._listeners.get(key)
            if listener is None:
                return False
            listener.leases.pop(lease_id, None)
            if not listener.leases:
                self._retire_listener(key, listener)
            return True

    def snapshot(self) -> list[dict[str, Any]]:
        """Describe the leased listeners that accept connections."""

        return [
            listener.describe("serving")
            for listener in self._listeners.values()
            if listener.leases and listener.server.is_serving()
        ]

    def draining(self) -> list[dict[str, Any]]:
        """Describe retired listeners whose connections are still draining."""

        return [listener.describe("draining") for listener in self._drains.values()]

    async def close(self) -> None:
        reaper = self._reaper_task
        self._reaper_task = None
        current = asyncio.current_task()
        async with self._lock:
            retired = list(self._listeners.values())
            self._listeners.clear()
            self._lease_keys.clear()
            for listener in retired:
                listener.leases.clear()
                self._stop_accepting(listener)
        drains = dict(self._drains)
        self._drains.clear()
        loop = asyncio.get_running_loop()
        tasks = [task for task in (reaper, *drains) if task is not None and task is not current]
        for task in tasks:
            task.cancel()
        # Tasks of an event loop that already ended were cancelled with it.
        await asyncio.gather(
            *(task for task in tasks if task.get_loop() is loop),
            return_exceptions=True,
        )
        for listener in (*retired, *drains.values()):
            listener.abort_connections()
            await self._wait_closed(listener)

    async def _bind_listener(self, host: str, port: int) -> _Listener:
        owner = self._server
        if owner is None or not getattr(owner, "started", False):
            raise RuntimeError("Application runtime is not ready to bind an ASGI listener.")

        config = owner.config
        loop = asyncio.get_running_loop()
        connections: weakref.WeakSet[asyncio.BaseTransport] = weakref.WeakSet()

        def create_protocol(
            protocol_loop: asyncio.AbstractEventLoop | None = None,
        ) -> asyncio.Protocol:
            protocol = cast(
                asyncio.Protocol,
                config.http_protocol_class(
                    config=config,
                    server_state=owner.server_state,
                    app_state=owner.lifespan.state,
                    _loop=protocol_loop,
                ),
            )
            return _track_connection(protocol, connections)

        public_server = await loop.create_server(
            create_protocol,
            host=host,
            port=port,
            ssl=config.ssl,
            backlog=config.backlog,
        )
        sockets = public_server.sockets or ()
        if not sockets:
            public_server.close()
            await public_server.wait_closed()
            raise RuntimeError("ASGI listener did not expose a bound socket.")
        actual_port = int(sockets[0].getsockname()[1])
        owner.servers.append(public_server)
        return _Listener(
            server=public_server,
            record={
                "host": host,
                "port": actual_port,
                "url": _listener_url(host, actual_port),
            },
            connections=connections,
        )

    def _listener_for_lease(self, lease_id: str) -> _Listener:
        key = self._lease_keys.get(lease_id)
        listener = self._listeners.get(key) if key is not None else None
        if listener is None or lease_id not in listener.leases or not listener.server.is_serving():
            raise KeyError("ASGI listener lease does not exist.")
        return listener

    def _lease_payload(self, listener: _Listener, lease_id: str) -> dict[str, Any]:
        return {
            **listener.record,
            "lease_id": lease_id,
            "lease_timeout_seconds": self.lease_timeout_seconds,
        }

    def _start_reaper(self) -> None:
        if self._reaper_task is None or self._reaper_task.done():
            self._reaper_task = asyncio.create_task(
                self._reap_expired_leases(),
                name="stackemic-asgi-listener-reaper",
            )

    async def _reap_expired_leases(self) -> None:
        expected_wake = time.monotonic() + self.reap_interval_seconds
        while True:
            await asyncio.sleep(self.reap_interval_seconds)
            now = time.monotonic()
            stall = now - expected_wake
            expected_wake = now + self.reap_interval_seconds
            async with self._lock:
                if stall > self.reap_interval_seconds:
                    # The event loop was stalled: heartbeats queued during the
                    # stall have not run yet, so the stall does not count
                    # against any lease.
                    for listener in self._listeners.values():
                        for lease_id in listener.leases:
                            listener.leases[lease_id] += stall
                for key, listener in list(self._listeners.items()):
                    for lease_id, deadline in list(listener.leases.items()):
                        if deadline <= now:
                            listener.leases.pop(lease_id, None)
                            self._lease_keys.pop(lease_id, None)
                    if not listener.leases:
                        self._retire_listener(key, listener)

    def _retire_listener(self, key: tuple[str, int], listener: _Listener) -> None:
        """Stop one listener and drain its connections outside the lease lock."""

        for lease_id in tuple(listener.leases):
            self._lease_keys.pop(lease_id, None)
        listener.leases.clear()
        if self._listeners.get(key) is listener:
            self._listeners.pop(key, None)
        self._stop_accepting(listener)
        task = asyncio.create_task(
            self._drain(listener),
            name=f"stackemic-asgi-listener-drain-{listener.record['port']}",
        )
        self._drains[task] = listener
        task.add_done_callback(self._forget_drain)

    def _forget_drain(self, task: asyncio.Task[None]) -> None:
        self._drains.pop(task, None)

    def _stop_accepting(self, listener: _Listener) -> None:
        listener.server.close()
        owner = self._server
        if owner is not None:
            try:
                owner.servers.remove(listener.server)
            except ValueError:
                pass

    async def _drain(self, listener: _Listener) -> None:
        deadline = time.monotonic() + self.lease_timeout_seconds
        while listener.open_connections() and time.monotonic() < deadline:
            await asyncio.sleep(_DRAIN_POLL_SECONDS)
        remaining = len(listener.open_connections())
        if remaining:
            logger.warning(
                "Closing %d connection(s) left on released ASGI listener %s after %.1f s.",
                remaining,
                listener.record["url"],
                self.lease_timeout_seconds,
            )
            listener.abort_connections()
        await self._wait_closed(listener)

    @staticmethod
    async def _wait_closed(listener: _Listener) -> None:
        get_loop = getattr(listener.server, "get_loop", None)
        if callable(get_loop) and get_loop() is not asyncio.get_running_loop():
            return
        try:
            async with asyncio.timeout(_CLOSE_WAIT_SECONDS):
                await listener.server.wait_closed()
        except asyncio.TimeoutError:
            logger.warning(
                "ASGI listener %s did not finish closing within %.1f s.",
                listener.record["url"],
                _CLOSE_WAIT_SECONDS,
            )


def _track_connection(
    protocol: asyncio.Protocol,
    connections: weakref.WeakSet[asyncio.BaseTransport],
) -> asyncio.Protocol:
    """Record each accepted transport; it stays the same across protocol upgrades."""

    connection_made = protocol.connection_made

    def track(transport: asyncio.BaseTransport) -> None:
        connections.add(transport)
        connection_made(transport)

    protocol.connection_made = track  # type: ignore[method-assign]
    return protocol


def _listener_url(host: str, port: int) -> str:
    url_host = f"[{host}]" if ":" in host and not host.startswith("[") else host
    return f"http://{url_host}:{port}"


__all__ = ["ASGIListenerManager", "LEASE_TIMEOUT_ENVIRONMENT_KEY"]
