"""Authenticated ASGI control plane around one assembled Stackemic app."""

from __future__ import annotations

import asyncio
import errno
import hashlib
import hmac
import itertools
import json
import logging
import math
import os
import re
import time
import uuid
from collections.abc import Awaitable, Callable, Mapping
from functools import partial
from pathlib import Path
from typing import Any

from stackemic.adapters.sdk import ApplicationInvocationContext, RuntimeInvocationCapability
from stackemic.core.contracts.workspace import RUNTIME_BRIDGE, RUNTIME_BRIDGE_STATE_KEY
from stackemic.runtime.serve.lifecycle import CONTROL_STOP_REASONS
from stackemic.runtime.serve.startup_report import startup_facts

from .caller_environment import caller_environment_digest, parse_caller_environment
from .cli_scheduler import CliQueueTimeout, CliSchedulerOverloaded, WorkspaceCliScheduler
from .cli_workers import CliRequest, CliRunner
from .credentials import CredentialUnavailable, UnknownServer, issue_credential_headers
from .diagnostics import runtime_stack_dump
from .identity import APPLICATION_RUNTIME_API_VERSION
from .loop_monitor import EventLoopLagMonitor

Receive = Callable[[], Awaitable[dict[str, Any]]]
Send = Callable[[dict[str, Any]], Awaitable[None]]
RuntimeRouteHandler = Callable[[Receive, Send], Awaitable[None]]

_QUEUE_HEARTBEAT_SECONDS = 5.0
_LOGGER = logging.getLogger("stackemic.runtime.shutdown")
# Bound for the answer that a stop sends to a request it cancelled.
_STOPPED_ANSWER_SECONDS = 1.0


def request_label(scope: Mapping[str, Any]) -> str:
    """Name a request by its method and endpoint, never by its request data."""

    method = (
        "WEBSOCKET"
        if scope.get("type") == "websocket"
        else str(scope.get("method") or "HTTP").upper()
    )
    state = scope.get("state")
    if isinstance(state, Mapping):
        owner = state.get("route_owner")
        name = state.get("route_method")
        if isinstance(owner, str) and owner and isinstance(name, str) and name:
            return f"{method} {owner}.{name}"
    path = str(scope.get("path") or "")
    if path.startswith("/_stackemic/runtime/"):
        section = path.removeprefix("/_stackemic/runtime/").split("/", 1)[0]
        return f"{method} /_stackemic/runtime/{section}"
    endpoint = scope.get("endpoint")
    name = getattr(endpoint, "__qualname__", None)
    if isinstance(name, str) and name:
        module = getattr(endpoint, "__module__", None)
        return f"{method} {module}.{name}" if module else f"{method} {name}"
    return f"{method} with no matched route"


class ApplicationRuntimeASGI:
    def __init__(
        self,
        *,
        stackemic: Any,
        app_name: str,
        runtime_identity: dict[str, Any],
        runtime_fingerprint: str,
        token: str,
        base_url: str,
        request_shutdown: Callable[[str], None],
        acquire_asgi_listener: Callable[[str, int], Awaitable[dict[str, Any]]],
        heartbeat_asgi_listener: Callable[[str], Awaitable[dict[str, Any]]],
        release_asgi_listener: Callable[[str], Awaitable[bool]],
        asgi_listeners: Callable[[], list[dict[str, Any]]],
        draining_asgi_listeners: Callable[[], list[dict[str, Any]]],
        cli_scheduler: WorkspaceCliScheduler,
        cli_runner: CliRunner,
        artifact_identity: str | None = None,
        schema_attestation: dict[str, Any] | None = None,
        process_started_at: float | None = None,
        loop_monitor: EventLoopLagMonitor | None = None,
    ) -> None:
        self.stackemic = stackemic
        self.target = stackemic.app
        self.app_name = app_name
        self.runtime_identity = dict(runtime_identity)
        self.runtime_fingerprint = runtime_fingerprint
        self.artifact_identity = artifact_identity or str(
            self.runtime_identity.get("artifact_identity") or runtime_fingerprint
        )
        self.schema_attestation = dict(
            schema_attestation or {"configured": False, "verified": True}
        )
        self.token = token
        self.base_url = base_url.rstrip("/")
        self.request_shutdown = request_shutdown
        self.acquire_asgi_listener = acquire_asgi_listener
        self.heartbeat_asgi_listener = heartbeat_asgi_listener
        self.release_asgi_listener = release_asgi_listener
        self.asgi_listeners = asgi_listeners
        self.draining_asgi_listeners = draining_asgi_listeners
        self.runtime_id = str(uuid.uuid4())
        self.started_at = float(process_started_at or time.time())
        self._shutting_down = False
        self._open_requests: dict[int, Mapping[str, Any]] = {}
        self._request_keys = itertools.count()
        self._cancelled_requests = 0
        self._cli_scheduler = cli_scheduler
        self._cli_runner = cli_runner
        self._loop_monitor = loop_monitor or EventLoopLagMonitor()
        self._routes: dict[tuple[str, str], RuntimeRouteHandler] = {
            ("GET", "/_stackemic/runtime/ready"): self._handle_ready,
            ("GET", "/_stackemic/runtime/stack"): self._handle_stack,
            ("GET", "/_stackemic/runtime/cli/commands"): self._handle_cli_commands,
            ("GET", "/_stackemic/runtime/asgi/listeners"): self._handle_listeners,
            ("POST", "/_stackemic/runtime/asgi/listeners"): self._handle_acquire_listener,
            (
                "POST",
                "/_stackemic/runtime/asgi/listeners/heartbeat",
            ): self._handle_heartbeat_listener,
            ("DELETE", "/_stackemic/runtime/asgi/listeners"): self._handle_release_listener,
            ("POST", "/_stackemic/runtime/cli"): self._handle_cli,
            ("POST", "/_stackemic/runtime/shutdown"): self._handle_shutdown,
            (
                "POST",
                "/_stackemic/runtime/network/revocations",
            ): self._handle_network_revocations,
            ("POST", "/_stackemic/runtime/credentials"): self._handle_credential,
        }

    async def __call__(
        self,
        scope: dict[str, Any],
        receive: Receive,
        send: Send,
    ) -> None:
        # The lifespan scope arrives first, so measurement covers the whole run.
        self._loop_monitor.start()
        if scope.get("type") == "lifespan":
            await self.target(scope, receive, send)
            return
        key = next(self._request_keys)
        self._open_requests[key] = scope
        started = False
        event_stream = False

        async def tracked_send(message: dict[str, Any]) -> None:
            nonlocal started, event_stream
            if message.get("type") in {"http.response.start", "websocket.accept"}:
                started = True
                event_stream = _is_event_stream(message)
            await send(message)

        try:
            await self._dispatch(scope, receive, tracked_send)
        except asyncio.CancelledError:
            if not self._shutting_down:
                raise
            self._cancelled_requests += 1
            _LOGGER.warning(
                "Cancelled %s: the runtime stopped before the request ended.",
                request_label(scope),
            )
            if started and str(scope.get("type") or "") == "http" and not event_stream:
                # A truncated body must not look complete: the connection breaks.
                raise
            # The stop ended the request after the drain limit: answer it so that the
            # client can retry, instead of a server error or a silent close.
            await self._end_stopped_request(scope, send, started=started)
        finally:
            self._open_requests.pop(key, None)

    async def _end_stopped_request(
        self,
        scope: dict[str, Any],
        send: Send,
        *,
        started: bool,
    ) -> None:
        kind = str(scope.get("type") or "")
        try:
            if kind == "websocket":
                # 1012 (service restart) tells a WebSocket client to reconnect.
                message = {"type": "websocket.close", "code": 1012, "reason": "runtime stopping"}
                async with asyncio.timeout(_STOPPED_ANSWER_SECONDS):
                    await send(message)
            elif kind == "http" and started:
                # An event stream is a sequence of whole messages: ending it lets the
                # client see which requests stayed unanswered.
                async with asyncio.timeout(_STOPPED_ANSWER_SECONDS):
                    await send({"type": "http.response.body", "body": b"", "more_body": False})
            elif kind == "http":
                async with asyncio.timeout(_STOPPED_ANSWER_SECONDS):
                    await self._send_json(
                        send,
                        503,
                        {
                            "code": "application_runtime_stopping",
                            "error": (
                                "The application runtime stopped before this request "
                                "ended; retry it."
                            ),
                            "retryable": True,
                        },
                        extra_headers=((b"retry-after", b"1"),),
                    )
        except Exception:
            # The connection is already gone; the request stays counted as cancelled.
            return

    async def _dispatch(
        self,
        scope: dict[str, Any],
        receive: Receive,
        send: Send,
    ) -> None:
        if str(scope.get("type") or "") != "http":
            await self.target(scope, receive, send)
            return
        path = str(scope.get("path") or "")
        if not path.startswith("/_stackemic/runtime/"):
            await self.target(scope, receive, send)
            return
        runtime_mount = self._runtime_mount(path)
        if await self._reject_invalid_runtime_request(
            scope,
            send,
            path=path,
            private_mount=runtime_mount is not None,
        ):
            return
        if runtime_mount is not None:
            await self._invoke_runtime_mount(
                scope=scope,
                receive=receive,
                send=send,
                mount=runtime_mount,
            )
            return
        method = str(scope.get("method") or "GET").upper()
        handler = self._runtime_handler(method, path)
        if handler is None:
            await self._send_json(send, 404, {"error": "runtime endpoint not found"})
            return
        await handler(receive, send)

    def _runtime_handler(self, method: str, path: str) -> RuntimeRouteHandler | None:
        invocation_prefix = "/_stackemic/runtime/cli/invocations/"
        if method == "GET" and path.startswith(invocation_prefix):
            invocation_id = path.removeprefix(invocation_prefix)
            return partial(self._handle_cli_invocation, invocation_id)
        return self._routes.get((method, path))

    async def _reject_invalid_runtime_request(
        self,
        scope: dict[str, Any],
        send: Send,
        *,
        path: str,
        private_mount: bool,
    ) -> bool:
        if not self._authorized(scope, private_mount=private_mount):
            await self._send_json(send, 401, {"error": "invalid runtime token"})
            return True
        control_paths = {
            "/_stackemic/runtime/ready",
            "/_stackemic/runtime/stack",
            "/_stackemic/runtime/shutdown",
        }
        if path not in control_paths and not self._artifact_compatible(scope):
            await self._send_json(send, 409, {"error": "runtime artifact identity mismatch"})
            return True
        return False

    async def _handle_ready(self, receive: Receive, send: Send) -> None:
        del receive
        await self._send_json(send, 200, self.readiness())

    async def _handle_stack(self, receive: Receive, send: Send) -> None:
        del receive
        await self._send_json(send, 200, runtime_stack_dump())

    async def _handle_cli_commands(self, receive: Receive, send: Send) -> None:
        del receive
        cli = getattr(self.stackemic, "cli", None)
        if cli is None:
            await self._send_json(
                send,
                404,
                {"error": f"Installed app '{self.app_name}' has no CLI adapter configured."},
            )
            return
        await self._send_json(send, 200, dict(cli.to_dict()))

    async def _handle_listeners(self, receive: Receive, send: Send) -> None:
        del receive
        await self._send_json(send, 200, self.asgi_listeners())

    async def _handle_acquire_listener(self, receive: Receive, send: Send) -> None:
        payload = await self._read_json(receive)
        host = payload.get("host") if isinstance(payload, dict) else None
        port = payload.get("port") if isinstance(payload, dict) else None
        if not isinstance(host, str) or isinstance(port, bool) or not isinstance(port, int):
            await self._send_json(
                send,
                400,
                {"error": "host must be a string and port must be an integer"},
            )
            return
        try:
            listener = await self.acquire_asgi_listener(host, port)
        except ValueError as exc:
            await self._send_json(send, 400, {"error": str(exc)})
            return
        except (OSError, RuntimeError) as exc:
            error = {"error": str(exc)}
            if getattr(exc, "errno", None) == errno.EADDRINUSE:
                error = {
                    "error": f"The address {host}:{port} is already in use.",
                    "code": "address_in_use",
                }
            await self._send_json(send, 409, error)
            return
        await self._send_json(send, 200, listener)

    async def _handle_credential(self, receive: Receive, send: Send) -> None:
        # Neither the body nor the answer is logged: the answer is a secret.
        payload = await self._read_json(receive)
        server = payload.get("server") if payload is not None else None
        account = payload.get("account") if payload is not None else None
        if not isinstance(server, str) or not (account is None or isinstance(account, str)):
            await self._send_json(
                send, 400, {"error": "server must be a string, account a string or null"}
            )
            return
        try:
            headers = await issue_credential_headers(self.stackemic, server, account)
        except UnknownServer as exc:
            await self._send_json(send, 404, {"error": str(exc)})
        except (LookupError, ValueError) as exc:
            await self._send_json(send, 400, {"error": str(exc)})
        except CredentialUnavailable as exc:
            await self._send_json(send, 409, {"error": str(exc)})
        else:
            await self._send_json(send, 200, {"headers": headers})

    async def _handle_heartbeat_listener(self, receive: Receive, send: Send) -> None:
        lease_id = self._lease_id(await self._read_json(receive))
        if lease_id is None:
            await self._send_json(send, 400, {"error": "lease_id must be a non-empty string"})
            return
        try:
            listener = await self.heartbeat_asgi_listener(lease_id)
        except KeyError:
            await self._send_json(send, 404, {"error": "ASGI listener lease does not exist"})
            return
        await self._send_json(send, 200, listener)

    async def _handle_release_listener(self, receive: Receive, send: Send) -> None:
        lease_id = self._lease_id(await self._read_json(receive))
        if lease_id is None:
            await self._send_json(send, 400, {"error": "lease_id must be a non-empty string"})
            return
        released = await self.release_asgi_listener(lease_id)
        await self._send_json(send, 200, {"released": released})

    async def _handle_cli(self, receive: Receive, send: Send) -> None:
        payload = await self._read_json(receive)
        if not isinstance(payload, dict):
            await self._send_json(send, 400, {"error": "argv must be a list of strings"})
            return
        argv = payload.get("argv")
        if not isinstance(argv, list) or not all(isinstance(item, str) for item in argv):
            await self._send_json(send, 400, {"error": "argv must be a list of strings"})
            return
        application = payload.get("application")
        if application is not None and (
            not isinstance(application, str) or not application.strip()
        ):
            await self._send_json(
                send,
                400,
                {"error": "application must be a non-empty string"},
            )
            return
        if isinstance(application, str):
            application = application.strip()
        queue_timeout_seconds = self._queue_timeout_seconds(payload.get("queue_timeout_seconds"))
        if queue_timeout_seconds is None:
            await self._send_json(
                send,
                400,
                {"error": "queue_timeout_seconds must be a positive number of seconds"},
            )
            return
        workspace = self._workspace_path(payload.get("workspace"))
        if workspace is None:
            await self._send_json(
                send,
                400,
                {"error": "workspace must be an absolute directory path"},
            )
            return
        try:
            invocation_context = ApplicationInvocationContext.from_payload(
                payload.get("application_context"),
                provenance="installed-cli",
            )
        except ValueError as exc:
            await self._send_json(send, 400, {"error": str(exc)})
            return
        requested_coalescing_key = payload.get("coalescing_key")
        if requested_coalescing_key is not None and (
            not isinstance(requested_coalescing_key, str)
            or not requested_coalescing_key
            or len(requested_coalescing_key) > 256
        ):
            await self._send_json(
                send,
                400,
                {"error": "coalescing_key must be a non-empty string of at most 256 characters"},
            )
            return
        try:
            environment = parse_caller_environment(payload.get("environment"))
        except ValueError as exc:
            await self._send_json(send, 400, {"error": str(exc)})
            return
        read_only = self._cli_read_only(argv, application)
        coalescing_key = None
        if read_only and requested_coalescing_key:
            coalescing_key = hashlib.sha256(
                json.dumps(
                    {
                        "application_context": invocation_context.to_payload(),
                        "argv": argv,
                        "application": application,
                        "environment": caller_environment_digest(environment),
                        "input_identity": requested_coalescing_key,
                    },
                    sort_keys=True,
                    separators=(",", ":"),
                ).encode("utf-8")
            ).hexdigest()
        factories = getattr(self.stackemic, "factories", None)
        request = CliRequest(
            argv=tuple(argv),
            workspace=str(workspace),
            application_context=invocation_context.to_payload(),
            application=application,
            environment=environment,
            factory_revisions=factories.snapshots() if factories is not None else {},
        )
        try:
            handle = await self._cli_scheduler.submit(
                workspace,
                partial(self._cli_runner.run, request),
                command_category=self._cli_command_category(argv, application),
                read_only=read_only,
                coalescing_key=coalescing_key,
                queue_timeout_seconds=queue_timeout_seconds,
            )
        except CliSchedulerOverloaded as exc:
            await self._send_json(
                send,
                429,
                {
                    "code": "application_runtime_cli_overloaded",
                    "error": str(exc),
                    "queue_depth": exc.queue_depth,
                    "retryable": True,
                },
                extra_headers=((b"retry-after", str(exc.retry_after_seconds).encode("ascii")),),
            )
            return

        try:
            await self._send_json_start(
                send,
                200,
                extra_headers=(
                    (b"x-stackemic-invocation-id", handle.invocation_id.encode("ascii")),
                ),
            )
        except asyncio.CancelledError:
            await handle.disconnect()
            raise
        except (OSError, RuntimeError):
            await handle.disconnect()
            return
        result_task = asyncio.create_task(handle.result())
        disconnect_task = asyncio.create_task(self._wait_for_disconnect(receive))
        # Queued work sends JSON whitespace, so client read timeouts measure
        # execution time and not time spent behind other workspace commands.
        heartbeat_seconds = min(_QUEUE_HEARTBEAT_SECONDS, queue_timeout_seconds / 4)
        try:
            while True:
                done, _pending = await asyncio.wait(
                    {result_task, disconnect_task},
                    timeout=heartbeat_seconds,
                    return_when=asyncio.FIRST_COMPLETED,
                )
                if disconnect_task in done:
                    await handle.disconnect()
                    result_task.cancel()
                    await asyncio.gather(result_task, return_exceptions=True)
                    return
                if result_task in done:
                    break
                if handle.queued:
                    try:
                        await send({"type": "http.response.body", "body": b" ", "more_body": True})
                    except (OSError, RuntimeError):
                        await handle.disconnect()
                        result_task.cancel()
                        await asyncio.gather(result_task, return_exceptions=True)
                        return
            disconnect_task.cancel()
            await asyncio.gather(disconnect_task, return_exceptions=True)
            try:
                result = result_task.result()
            except CliQueueTimeout as exc:
                result = {
                    "code": "application_runtime_cli_queue_timeout",
                    "error": str(exc),
                    "invocation": exc.diagnostic,
                    "queue_timeout_seconds": exc.queue_timeout_seconds,
                    "retryable": True,
                }
            await self._send_json_body(send, result)
        except asyncio.CancelledError:
            result_task.cancel()
            await asyncio.gather(result_task, return_exceptions=True)
            await handle.disconnect()
            raise
        finally:
            disconnect_task.cancel()

    async def _handle_cli_invocation(
        self,
        invocation_id: str,
        receive: Receive,
        send: Send,
    ) -> None:
        del receive
        if re.fullmatch(r"[0-9a-f]{32}", invocation_id) is None:
            await self._send_json(send, 404, {"error": "CLI invocation does not exist"})
            return
        diagnostic = self._cli_scheduler.diagnostic(invocation_id)
        if diagnostic is None:
            await self._send_json(send, 404, {"error": "CLI invocation does not exist"})
            return
        await self._send_json(send, 200, diagnostic)

    async def _handle_network_revocations(self, receive: Receive, send: Send) -> None:
        del receive
        network = getattr(self.stackemic, "network", None)
        if network is None:
            await self._send_json(send, 404, {"error": "the node network is disabled"})
            return
        if not network.running:
            await self._send_json(send, 200, {"refreshed": False})
            return
        await network.on_loop(network.revocations_changed)
        await self._send_json(send, 200, {"refreshed": True})

    async def _handle_shutdown(self, receive: Receive, send: Send) -> None:
        payload = await self._read_json(receive)
        reason = payload.get("reason") if isinstance(payload, dict) else None
        if reason not in CONTROL_STOP_REASONS:
            await self._send_json(send, 400, {"error": "invalid shutdown reason"})
            return
        expected_runtime_id = payload.get("runtime_id") if isinstance(payload, dict) else None
        expected_fingerprint = (
            payload.get("runtime_fingerprint") if isinstance(payload, dict) else None
        )
        if (
            expected_runtime_id != self.runtime_id
            or expected_fingerprint != self.runtime_fingerprint
        ):
            await self._send_json(send, 409, {"error": "runtime generation changed"})
            return
        self.mark_stopping()
        await self._send_json(send, 200, {"status": "shutting_down"})
        self.request_shutdown(reason)

    def mark_stopping(self) -> None:
        """Answer readiness with ``stopping`` from the first stop request on."""

        self._shutting_down = True

    @property
    def cancelled_requests(self) -> int:
        """Requests that the stop ended before they returned."""

        return self._cancelled_requests

    def abandon_open_requests(self) -> int:
        """Count and log the requests that ignored cancellation; the process exits next."""

        abandoned = list(self._open_requests.values())
        self._open_requests.clear()
        for scope in abandoned:
            _LOGGER.warning(
                "Abandoned %s: the request ignored its cancellation, so the runtime "
                "exits without it.",
                request_label(scope),
            )
        self._cancelled_requests += len(abandoned)
        return len(abandoned)

    @staticmethod
    def _lease_id(payload: dict[str, Any] | None) -> str | None:
        lease_id = payload.get("lease_id") if isinstance(payload, dict) else None
        return lease_id if isinstance(lease_id, str) and lease_id else None

    def readiness(self) -> dict[str, Any]:
        mode = str(getattr(self.stackemic, "mode", "prod"))
        config = getattr(self.stackemic, "config", None)
        config_hash = str(getattr(config, "hash", "") or getattr(config, "config_hash", ""))
        return {
            "status": "stopping" if self._shutting_down else "ready",
            "source": "stackemic-application-runtime",
            "api_version": APPLICATION_RUNTIME_API_VERSION,
            "capabilities": [
                "application",
                "cli",
                "mcp-runtime-bridge",
                "asgi",
            ],
            "pid": os.getpid(),
            "runtime_id": self.runtime_id,
            "app_name": self.app_name,
            "runtime_identity": self.runtime_identity,
            "runtime_fingerprint": self.runtime_fingerprint,
            "artifact_identity": self.artifact_identity,
            "schema_attestation": self.schema_attestation,
            "process_started_at": self.started_at,
            "url": self.base_url,
            "mode": mode,
            "config_hash": config_hash,
            "request_timeout_seconds": float(
                getattr(self.stackemic, "request_timeout_seconds", 30.0)
            ),
            "started_at": self.started_at,
            "mcp": self._mcp_metadata(),
            "asgi_listeners": self.asgi_listeners(),
            "asgi_listeners_draining": self.draining_asgi_listeners(),
            "cli": getattr(self.stackemic, "cli", None) is not None,
            "cli_invocations": self._cli_scheduler.snapshot(),
            "cli_workers": self._cli_runner.snapshot(),
            "event_loop": self._loop_monitor.snapshot(),
            "worker_pools": self.stackemic.workers.snapshot(),
            "startup_report": startup_facts(self.stackemic),
        }

    def shutdown_cli_scheduler(self) -> None:
        self._cli_scheduler.shutdown()
        self._cli_runner.shutdown()

    def _mcp_metadata(self) -> dict[str, Any]:
        output = dict(getattr(self.stackemic, "outputs", {}) or {}).get("fastmcp")
        runtime_mounts = tuple(getattr(output, "runtime_mounts", ()) or ())
        runtime_auth: dict[str, str] = {}
        for mount in runtime_mounts:
            mount_metadata = dict(getattr(mount, "metadata", {}) or {})
            server = str(mount_metadata.get("server") or "")
            installed_auth = str(mount_metadata.get("installed_auth") or "")
            if (
                not server
                or installed_auth not in {"application-context", "runtime-capability", "public"}
                or server in runtime_auth
            ):
                raise RuntimeError("FastMCP runtime mount metadata is invalid.")
            runtime_auth[server] = installed_auth
        runtime_servers = sorted(runtime_auth)
        metadata = dict(getattr(output, "metadata", {}) or {}) if output is not None else {}
        servers = metadata.get("servers", {})
        if not isinstance(servers, dict):
            servers = {}
        public_endpoints: dict[str, dict[str, str]] = {}
        for name, record in servers.items():
            if not isinstance(record, dict):
                continue
            transports = record.get("transports", {})
            if not isinstance(transports, dict):
                continue
            endpoints: dict[str, str] = {}
            for transport_name in ("streamable-http", "sse"):
                transport = transports.get(transport_name)
                transport_path = transport.get("path") if isinstance(transport, dict) else None
                if isinstance(transport_path, str) and transport_path.startswith("/"):
                    endpoints[transport_name] = f"{self.base_url}{transport_path}"
            if endpoints:
                public_endpoints[str(name)] = endpoints
        return {
            "runtime_servers": runtime_servers,
            "installed_auth": {name: runtime_auth[name] for name in runtime_servers},
            "public_endpoints": public_endpoints,
        }

    def _runtime_mount(self, path: str) -> Any | None:
        for output in dict(getattr(self.stackemic, "outputs", {}) or {}).values():
            for mount in tuple(getattr(output, "runtime_mounts", ()) or ()):
                mount_path = "/" + str(getattr(mount, "path", "") or "").strip("/")
                if path.rstrip("/") == mount_path.rstrip("/"):
                    return mount
        return None

    async def _invoke_runtime_mount(
        self,
        *,
        scope: dict[str, Any],
        receive: Callable[[], Awaitable[dict[str, Any]]],
        send: Callable[[dict[str, Any]], Awaitable[None]],
        mount: Any,
    ) -> None:
        mount_path = "/" + str(getattr(mount, "path", "") or "").strip("/")
        metadata = dict(getattr(mount, "metadata", {}) or {})
        server = str(metadata.get("server") or "")
        installed_auth = str(metadata.get("installed_auth") or "")
        if not server or installed_auth not in {
            "application-context",
            "runtime-capability",
            "public",
        }:
            raise RuntimeError("FastMCP runtime mount metadata is invalid.")

        headers = [
            (key, value)
            for key, value in scope.get("headers", ())
            if key.decode("latin-1").lower() != "x-stackemic-runtime-token"
        ]
        normalized_headers = {
            key.decode("latin-1").lower(): value.decode("latin-1") for key, value in headers
        }
        request_id = normalized_headers.get("x-request-id") or str(uuid.uuid4())
        state = dict(scope.get("state") or {})
        state["request_id"] = request_id
        state.pop("stackemic_runtime_capability", None)
        # The caller passed the runtime token check, so it is the local stdio bridge.
        state[RUNTIME_BRIDGE_STATE_KEY] = RUNTIME_BRIDGE
        if installed_auth == "runtime-capability":
            state["stackemic_runtime_capability"] = RuntimeInvocationCapability(
                runtime_id=self.runtime_id,
                app_name=self.app_name,
                server=server,
                request_id=request_id,
            )
        child_scope = dict(scope)
        child_scope.update(
            {
                "path": "/",
                "raw_path": b"/",
                "root_path": str(scope.get("root_path") or "") + mount_path,
                "headers": headers,
                "state": state,
            }
        )
        await mount.app(child_scope, receive, send)

    def _cli_read_only(self, argv: list[str], application: str | None = None) -> bool:
        policy = getattr(getattr(self.stackemic, "cli", None), "is_read_only", None)
        if not callable(policy):
            return False
        return bool(policy(argv)) if application is None else bool(policy(argv, application))

    def _cli_command_category(self, argv: list[str], application: str | None = None) -> str:
        category = getattr(getattr(self.stackemic, "cli", None), "command_category", None)
        if not callable(category):
            return "cli"
        return str(category(argv)) if application is None else str(category(argv, application))

    @staticmethod
    def _queue_timeout_seconds(value: Any) -> float | None:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return None
        seconds = float(value)
        if not math.isfinite(seconds) or seconds <= 0:
            return None
        return seconds

    @staticmethod
    def _workspace_path(value: Any) -> Path | None:
        if not isinstance(value, str) or not value.strip():
            return None
        candidate = Path(value)
        if not candidate.is_absolute() or not candidate.is_dir():
            return None
        return candidate.resolve()

    def _authorized(
        self,
        scope: dict[str, Any],
        *,
        private_mount: bool,
    ) -> bool:
        headers = {
            key.decode("latin-1").lower(): value.decode("latin-1")
            for key, value in scope.get("headers", ())
        }
        if private_mount:
            provided = headers.get("x-stackemic-runtime-token", "")
        else:
            authorization = headers.get("authorization", "")
            scheme, separator, credential = authorization.partition(" ")
            provided = credential if separator and scheme.lower() == "bearer" else ""
        return hmac.compare_digest(provided, self.token)

    def _artifact_compatible(self, scope: dict[str, Any]) -> bool:
        headers = {
            key.decode("latin-1").lower(): value.decode("latin-1")
            for key, value in scope.get("headers", ())
        }
        provided = headers.get("x-stackemic-artifact-identity", "")
        return bool(provided) and hmac.compare_digest(provided, self.artifact_identity)

    @staticmethod
    async def _read_json(
        receive: Callable[[], Awaitable[dict[str, Any]]],
    ) -> dict[str, Any] | None:
        body = bytearray()
        more = True
        while more:
            message = await receive()
            body.extend(message.get("body", b""))
            more = bool(message.get("more_body", False))
        try:
            value = json.loads(bytes(body).decode("utf-8") or "{}")
        except (UnicodeDecodeError, json.JSONDecodeError):
            return None
        return value if isinstance(value, dict) else None

    @staticmethod
    async def _wait_for_disconnect(receive: Receive) -> None:
        while True:
            if (await receive()).get("type") == "http.disconnect":
                return

    @staticmethod
    async def _send_json(
        send: Callable[[dict[str, Any]], Awaitable[None]],
        status: int,
        payload: Any,
        *,
        extra_headers: tuple[tuple[bytes, bytes], ...] = (),
    ) -> None:
        body = json.dumps(payload, sort_keys=True).encode("utf-8")
        await ApplicationRuntimeASGI._send_json_start(
            send,
            status,
            content_length=len(body),
            extra_headers=extra_headers,
        )
        await ApplicationRuntimeASGI._send_json_body(send, payload, encoded=body)

    @staticmethod
    async def _send_json_start(
        send: Callable[[dict[str, Any]], Awaitable[None]],
        status: int,
        *,
        content_length: int | None = None,
        extra_headers: tuple[tuple[bytes, bytes], ...] = (),
    ) -> None:
        headers = [(b"content-type", b"application/json"), *extra_headers]
        if content_length is not None:
            headers.append((b"content-length", str(content_length).encode("ascii")))
        await send(
            {
                "type": "http.response.start",
                "status": status,
                "headers": headers,
            }
        )

    @staticmethod
    async def _send_json_body(
        send: Callable[[dict[str, Any]], Awaitable[None]],
        payload: Any,
        *,
        encoded: bytes | None = None,
    ) -> None:
        body = (
            encoded if encoded is not None else json.dumps(payload, sort_keys=True).encode("utf-8")
        )
        await send({"type": "http.response.body", "body": body})


def _is_event_stream(message: dict[str, Any]) -> bool:
    for name, value in message.get("headers") or ():
        if bytes(name).lower() == b"content-type":
            return bytes(value).split(b";", 1)[0].strip().lower() == b"text/event-stream"
    return False


__all__ = ["ApplicationRuntimeASGI"]
