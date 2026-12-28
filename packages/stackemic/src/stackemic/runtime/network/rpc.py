from __future__ import annotations

import asyncio
import logging
import uuid
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any, AsyncIterator, Awaitable, Callable, Iterator, Literal, Mapping, Protocol

from stackemic.adapters.sdk.serialization import to_json_compatible
from stackemic.core.execution.contracts import ExecutionRequest, ExecutionResult
from stackemic.core.execution.policies.normalize import normalize_policies
from stackemic.core.identity.tenancy import current_tenant, set_current_tenant, tenant_scope
from stackemic.mesh import (
    BlobNotFoundError,
    Certificate,
    CertificateSupersededError,
    NetworkConfigError,
    NetworkError,
    PeerAddress,
    PeerCallError,
    PeerConnection,
    PeerStream,
    PeerUnauthorizedError,
    PeerUnavailableError,
    ProtocolError,
)
from stackemic.mesh.config import MIN_MESSAGE_BYTES, PeerPrincipal, endpoint_label
from stackemic.mesh.framing import (
    CLOSE_INTERNAL,
    CLOSE_PROTOCOL,
    FRAME_BYTES,
    FRAME_HEAD,
    MAX_HEAD_BYTES,
    decode_head,
    read_frame,
)
from stackemic.mesh.protocol import (
    check_head,
    decode_request_body,
    decode_response,
    encode_error,
    encode_request,
    encode_response,
    encode_stream_refusal,
)

logger = logging.getLogger("stackemic.network")

Handler = Callable[["PeerSession", dict[str, Any]], Awaitable[Mapping[str, Any]]]

# Before hello a connection is not authenticated: anyone who knows the node ID can open it.
# It may send only small requests (a hello or a join request is a few kilobytes), one at a time,
# so it cannot fill memory before the hello timeout closes it.
PRE_HELLO_MAX_BYTES = 16 * 1024
# After hello, one connection runs at most this many requests at once; more streams wait.
MAX_CONCURRENT_STREAMS = 32
# A request that waits this long for one of those slots is logged: the peer only sees a time-out.
SLOT_WAIT_WARNING_SECONDS = 5.0
# Long-lived route and service streams of one connection; one more is refused with stream_limit.
MAX_OPEN_PEER_STREAMS = 64
# A stream that does not send its head in this time is reset.
HEAD_TIMEOUT_SECONDS = 10.0
MAX_FORWARDED_HEADERS = 16
MAX_FORWARDED_VALUE_CHARS = 1024

_STATUS: dict[type[BaseException], int] = {
    BlobNotFoundError: 404,
    ProtocolError: 400,
    PeerUnauthorizedError: 403,
    PermissionError: 403,
}


@dataclass
class PeerSession:
    """One authenticated connection. ``certificate`` stays ``None`` until hello succeeds."""

    connection: PeerConnection
    node_id: str
    certificate: Certificate | None = None
    application: str | None = None
    address: PeerAddress | None = None
    dialer: str = ""
    protocol: int | None = None
    # ``view`` sessions heartbeat and replicate; ``call`` sessions only carry calls.
    purpose: str = "view"
    last_used_at: float = 0.0
    # Long work (a stream, a download) that keeps a call session from closing as idle.
    holds: int = 0
    # The certificate is superseded: the admin serves only renewal and heartbeat.
    renewal_only: bool = False
    # A light member: call session only, no book, no view, no replication.
    light: bool = False
    # The display labels that a light member sends in its hello.
    labels: tuple[str, ...] = ()
    connected_at: float = 0.0


RENEWAL_ONLY_OPERATIONS = frozenset({"network.renew", "network.heartbeat"})
# What a light member may ask of a full member. Everything else is for full members.
LIGHT_OPERATIONS = frozenset(
    {"network.call", "network.members", "network.renew", "network.revocations"}
)
_SUPERSEDED_TEXT = "certificate is superseded: renew it with the admin"


@contextmanager
def holding(session: PeerSession) -> Iterator[None]:
    """Keep ``session`` from closing as idle while long work uses it."""

    session.holds += 1
    try:
        yield
    finally:
        session.holds -= 1


class OperationRegistry:
    def __init__(self) -> None:
        self._handlers: dict[str, tuple[Handler, bool]] = {}

    def register(self, op: str, handler: Handler, *, before_hello: bool = False) -> None:
        if op in self._handlers:
            raise ValueError(f"network operation is already registered: {op}")
        self._handlers[op] = (handler, before_hello)

    def resolve(self, op: str) -> tuple[Handler, bool]:
        try:
            return self._handlers[op]
        except KeyError:
            raise ProtocolError("unknown operation") from None


def _status_for(error: NetworkError) -> int:
    if isinstance(error, PeerCallError):
        return error.status
    for kind, status in _STATUS.items():
        if isinstance(error, kind):
            return status
    return 400


class StreamRouter(Protocol):
    async def serve(
        self, session: PeerSession, stream: PeerStream, head: dict[str, Any]
    ) -> None: ...


async def refuse(stream: PeerStream, stream_id: str, error: NetworkError) -> None:
    try:
        await stream.send(
            encode_stream_refusal(stream_id, error.code, str(error), _status_for(error))
        )
        await stream.finish()
    except NetworkError:
        pass


async def _serve_request(
    stream: PeerStream,
    request_id: str,
    op: Any,
    session: PeerSession,
    registry: OperationRegistry,
    *,
    max_bytes: int,
) -> bool:
    """Serve one request; return True when the caller must close the connection."""

    unauthorized = False
    try:
        limit = max_bytes if session.certificate is not None else PRE_HELLO_MAX_BYTES
        frame = await read_frame(stream, max_bytes=limit)
        if frame is None or frame[0] != FRAME_BYTES or not isinstance(op, str):
            raise ProtocolError("request is malformed")
        body = decode_request_body(frame[1])
        handler, before_hello = registry.resolve(op)
        if not before_hello and session.certificate is None:
            unauthorized = True
            raise PeerUnauthorizedError("hello is required before this operation")
        if session.renewal_only and op not in RENEWAL_ONLY_OPERATIONS:
            raise CertificateSupersededError(_SUPERSEDED_TEXT)
        if session.light and op not in LIGHT_OPERATIONS:
            raise PeerUnauthorizedError("a light member cannot use this operation")
        result = await handler(session, body)
        response = encode_response(request_id, result, max_bytes=max_bytes)
    except NetworkError as error:
        response = encode_error(request_id, error.code, str(error), _status_for(error))
    except asyncio.CancelledError:
        raise
    except Exception:
        logger.exception("network handler failed")
        response = encode_error(request_id, "internal_error", "internal error", 500)
    try:
        await stream.send(response)
        await stream.finish()
    except NetworkError:
        pass
    return unauthorized


@dataclass
class _Budget:
    requests: asyncio.Semaphore
    open_streams: int = 0
    # The connection already logged that its requests wait. It is reset when a slot is free at once.
    waiting_logged: bool = False

    @asynccontextmanager
    async def request_slot(self, node_id: str) -> AsyncIterator[None]:
        """Hold one request slot, and log once when the slots stay full."""

        if self.requests.locked():
            timer = asyncio.get_running_loop().call_later(
                SLOT_WAIT_WARNING_SECONDS, self._log_wait, node_id
            )
            try:
                await self.requests.acquire()
            finally:
                timer.cancel()
        else:
            await self.requests.acquire()
            self.waiting_logged = False
        try:
            yield
        finally:
            self.requests.release()

    def _log_wait(self, node_id: str) -> None:
        if self.waiting_logged:
            return
        self.waiting_logged = True
        logger.warning(
            "all %d request slots of the connection to %s are in use: a request has waited %g s",
            MAX_CONCURRENT_STREAMS,
            node_id,
            SLOT_WAIT_WARNING_SECONDS,
        )


async def _serve_one(
    stream: PeerStream,
    session: PeerSession,
    registry: OperationRegistry,
    budget: _Budget,
    *,
    max_bytes: int,
    router: StreamRouter | None,
    on_unauthorized: Callable[[], Awaitable[None]],
    light_stream_budget: int,
    clock: Callable[[], float],
) -> None:
    if session.light:
        session.last_used_at = clock()
    try:
        async with asyncio.timeout(HEAD_TIMEOUT_SECONDS):
            frame = await read_frame(stream, max_bytes=MAX_HEAD_BYTES)
        if frame is None or frame[0] != FRAME_HEAD:
            raise ProtocolError("a stream must start with a head")
        head = decode_head(frame[1])
        kind, stream_id = check_head(head)
    except (asyncio.TimeoutError, ProtocolError):
        await stream.reset(CLOSE_PROTOCOL)
        return
    except NetworkError:
        return
    if kind == "request":
        async with budget.request_slot(session.node_id):
            if await _serve_request(
                stream, stream_id, head.get("op"), session, registry, max_bytes=max_bytes
            ):
                await on_unauthorized()
        return
    if session.certificate is None:
        await refuse(stream, stream_id, PeerUnauthorizedError("hello is required before a stream"))
        await on_unauthorized()
        return
    if session.renewal_only:
        await refuse(stream, stream_id, CertificateSupersededError(_SUPERSEDED_TEXT))
        return
    if session.light and kind != "stream":
        await refuse(
            stream, stream_id, PeerUnauthorizedError("a light member opens only route streams")
        )
        return
    if router is None:
        await refuse(stream, stream_id, ProtocolError("streams are not served here"))
        return
    limit = light_stream_budget if session.light else MAX_OPEN_PEER_STREAMS
    if budget.open_streams >= limit:
        await refuse(stream, stream_id, PeerCallError("stream_limit", "too many open streams", 429))
        return
    budget.open_streams += 1
    try:
        await router.serve(session, stream, head)
    except NetworkError as error:
        logger.debug("peer stream ended: %s", error)
    except asyncio.CancelledError:
        raise
    except Exception:
        logger.exception("peer stream handler failed")
        await stream.reset(CLOSE_INTERNAL)
    finally:
        budget.open_streams -= 1


async def serve_connection(
    session: PeerSession,
    registry: OperationRegistry,
    *,
    max_bytes: int,
    on_unauthorized: Callable[[], Awaitable[None]],
    light_stream_budget: int,
    clock: Callable[[], float],
    router: StreamRouter | None = None,
) -> None:
    """Serve every accepted stream of one connection until it closes."""

    tasks: set[asyncio.Task[None]] = set()
    accepted = asyncio.Semaphore(
        MAX_CONCURRENT_STREAMS + max(MAX_OPEN_PEER_STREAMS, light_stream_budget)
    )
    budget = _Budget(requests=asyncio.Semaphore(MAX_CONCURRENT_STREAMS))
    try:
        while True:
            await accepted.acquire()
            if session.certificate is None and tasks:
                # Not authenticated yet: the next stream waits until the one in flight ends.
                await asyncio.wait(set(tasks))
            try:
                stream = await session.connection.accept_stream()
            except PeerUnavailableError:
                accepted.release()
                return
            task = asyncio.create_task(
                _serve_one(
                    stream,
                    session,
                    registry,
                    budget,
                    max_bytes=max_bytes,
                    router=router,
                    on_unauthorized=on_unauthorized,
                    light_stream_budget=light_stream_budget,
                    clock=clock,
                )
            )
            tasks.add(task)
            task.add_done_callback(tasks.discard)
            task.add_done_callback(lambda _: accepted.release())
    finally:
        for task in tuple(tasks):
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)


async def request(
    connection: PeerConnection,
    op: str,
    body: Mapping[str, Any],
    *,
    max_bytes: int,
    timeout: float,
) -> dict[str, Any]:
    request_id, data = encode_request(op, body, max_bytes=max_bytes)
    try:
        async with asyncio.timeout(timeout):
            stream = await connection.open_stream()
            await stream.send(data)
            await stream.finish()
            frame = await read_frame(stream, max_bytes=max_bytes)
            if frame is None or frame[0] != FRAME_BYTES:
                raise ProtocolError("response is malformed")
            return decode_response(frame[1], request_id=request_id)
    except asyncio.TimeoutError as error:
        raise PeerUnavailableError(f"peer did not answer {op} in time") from error


def smaller_message_limit(limit: int) -> int:
    """The limit to ask for after a request that did not finish in time."""

    return max(MIN_MESSAGE_BYTES, limit // 2)


def larger_message_limit(limit: int, ceiling: int) -> int:
    """The limit to ask for after a request that finished in time."""

    return min(ceiling, limit * 2)


class PeerTransportRequest:
    """Transport request for peer calls, shaped like the request objects policies read."""

    transport = "peer"

    def __init__(
        self,
        *,
        principal: PeerPrincipal,
        request_id: str,
        headers: Mapping[str, str] | None = None,
    ) -> None:
        self.headers: dict[str, str] = dict(headers or {})
        self.request_id = request_id
        self.method = "PEER"
        self.url = f"peer://{principal.node_id}"
        self.client = None
        self.state = SimpleNamespace(
            user=principal,
            request_id=request_id,
            principal_id=f"node:{principal.node_id}",
        )


def _is_websocket(route: Any) -> bool:
    return (
        str(getattr(route, "http_method", "")).upper() == "WEBSOCKET"
        or getattr(route.options, "websocket_message_schema", None) is not None
    )


ExposedKind = Literal["call", "stream", "websocket"]


@dataclass(frozen=True)
class ExposedRoute:
    route: Any
    kind: ExposedKind


def route_kind(route: Any) -> ExposedKind:
    return "websocket" if _is_websocket(route) else "stream" if route.options.stream else "call"


def build_exposed(app: Any, expose: tuple[Callable[..., Any], ...]) -> dict[str, ExposedRoute]:
    """Resolve each ``Network.expose`` endpoint method to its route, keyed by route id."""

    exposed: dict[str, ExposedRoute] = {}
    for endpoint in expose:
        route = app._managed_execution.route_for_callable(endpoint)
        if route is None:
            raise NetworkConfigError(
                f"network.expose key {endpoint_label(endpoint)} is not a mounted endpoint"
            )
        owner = app.factories.owns_route(route.id)
        if owner is not None:
            raise NetworkConfigError(
                f"network.expose route {route.id} belongs to refreshable Factory '{owner}'; "
                "refreshable endpoints are not network-exposed"
            )
        if route.id in exposed:
            raise NetworkConfigError(f"network.expose names route {route.id} twice")
        if route.returns_file:
            raise NetworkConfigError(
                f"network.expose route {route.id} returns DownloadFile; "
                "file responses are served over HTTP only"
            )
        auth = normalize_policies(getattr(route.options, "policies", {}) or {}).get("auth") or {}
        if not auth.get("permissions"):
            raise NetworkConfigError(
                f"network.expose route {route.id} has no permissions=: a peer call needs a permission"
            )
        exposed[route.id] = ExposedRoute(route, route_kind(route))
    return exposed


def _failure(result: Any) -> PeerCallError:
    status = int(getattr(result, "status", 500))
    detail = result.data.get("detail") if isinstance(getattr(result, "data", None), dict) else None
    detail = detail if isinstance(detail, dict) else {}
    error = getattr(result, "error", None)
    code = str(getattr(error, "code", None) or detail.get("code") or "endpoint_error")
    message = str(detail.get("message") or error or f"endpoint failed with status {status}")
    return PeerCallError(code, message, status)


def peer_execution_request(
    route: Any,
    certificate: Certificate,
    payload: Mapping[str, Any],
    headers: Mapping[str, str] | None = None,
) -> ExecutionRequest:
    request_id = str(uuid.uuid4())
    principal = PeerPrincipal(
        certificate.node,
        tuple(certificate.permissions),
        certificate.tenant,
        certificate=certificate,
    )
    return ExecutionRequest(
        route_spec=route,
        payload=dict(payload),
        transport_request=PeerTransportRequest(
            principal=principal, request_id=request_id, headers=headers
        ),
        request_id=request_id,
        ctx={"transport": "peer", "peer_node_id": certificate.node},
        state={"route_id": route.id},
    )


def exposed_for(
    exposed: Mapping[str, ExposedRoute], session: PeerSession, key: Any
) -> tuple[ExposedRoute, Certificate]:
    certificate = session.certificate
    if certificate is None:
        raise PeerUnauthorizedError("hello is required")
    return exposed_to(exposed, key), certificate


def exposed_to(exposed: Mapping[str, ExposedRoute], key: Any) -> ExposedRoute:
    """The exposed route ``key``. The route permissions decide who may run it."""

    entry = exposed.get(key) if isinstance(key, str) else None
    if entry is None:
        raise PeerUnauthorizedError("route is not available to this node")
    return entry


def refuse_as_peer(exposed: Mapping[str, ExposedRoute], key: Any) -> None:
    """Raise the PeerCallError that a peer call to ``key`` would answer for an unexposed route."""

    try:
        exposed_to(exposed, key)
    except PeerUnauthorizedError as error:
        raise PeerCallError(error.code, str(error), _status_for(error)) from error


def _received_headers(app: Any, session: PeerSession, body: Mapping[str, Any]) -> dict[str, str]:
    """The forwarded headers of a ``network.call`` body."""

    value = body.get("headers", {})
    if (
        not isinstance(value, dict)
        or len(value) > MAX_FORWARDED_HEADERS
        or not all(isinstance(name, str) and isinstance(item, str) for name, item in value.items())
        or any(len(item) > MAX_FORWARDED_VALUE_CHARS for item in value.values())
    ):
        raise ProtocolError("headers are invalid")
    allowed = app._plugin_manager.forwarded_headers()
    headers: dict[str, str] = {}
    for name, item in value.items():
        lowered = name.lower()
        if lowered not in allowed:
            raise ProtocolError(f"header is not forwarded: {lowered}")
        headers[lowered] = item
    return headers


async def execute_peer_call(
    app: Any,
    exposed: Mapping[str, ExposedRoute],
    session: PeerSession,
    body: Mapping[str, Any],
) -> dict[str, Any]:
    """Run one exposed endpoint through the shared executor for an authenticated peer."""

    entry, certificate = exposed_for(exposed, session, body.get("route"))
    payload = body.get("payload", {})
    if not isinstance(payload, dict):
        raise ProtocolError("payload must be an object")
    if entry.kind != "call":
        raise ProtocolError("route is a stream; use open_stream")
    headers = _received_headers(app, session, body)
    return await run_peer_route(
        app, entry.route, certificate, payload, tenant=certificate.tenant, headers=headers
    )


async def run_peer_route(
    app: Any,
    route: Any,
    certificate: Certificate,
    payload: Mapping[str, Any],
    *,
    tenant: str | None,
    headers: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Execute a plain route as the node of ``certificate`` and return its JSON data.

    The route runs in ``tenant`` and in no tenant when it is ``None``, whatever tenant the caller
    has.
    """

    execution = peer_execution_request(route, certificate, payload, headers)
    if tenant is not None:
        with tenant_scope(tenant):
            result = await app._executor.execute(execution)
    else:
        previous = current_tenant()
        set_current_tenant(None)
        try:
            result = await app._executor.execute(execution)
        finally:
            set_current_tenant(previous)
    if not isinstance(result, ExecutionResult):
        raise PeerCallError("endpoint_error", "endpoint returned a stream", 500)
    if result.status // 100 != 2:
        raise _failure(result)
    return {"status": result.status, "data": to_json_compatible(result.data)}


__all__ = [
    "HEAD_TIMEOUT_SECONDS",
    "LIGHT_OPERATIONS",
    "ExposedRoute",
    "Handler",
    "MAX_CONCURRENT_STREAMS",
    "MAX_OPEN_PEER_STREAMS",
    "OperationRegistry",
    "PeerPrincipal",
    "PeerSession",
    "PeerTransportRequest",
    "PRE_HELLO_MAX_BYTES",
    "StreamRouter",
    "build_exposed",
    "execute_peer_call",
    "exposed_for",
    "exposed_to",
    "larger_message_limit",
    "peer_execution_request",
    "refuse",
    "refuse_as_peer",
    "request",
    "route_kind",
    "run_peer_route",
    "serve_connection",
    "smaller_message_limit",
]
