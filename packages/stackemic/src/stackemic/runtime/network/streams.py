"""Route streams: the server side (``PeerStreamService``) and the client opener."""

from __future__ import annotations

import asyncio
import contextlib
from typing import TYPE_CHECKING, Any, Mapping

from stackemic.core.execution.contracts import ExecutionResult
from stackemic.core.identity.tenancy import tenant_scope
from stackemic.mesh import (
    NetworkError,
    PeerCallError,
    PeerChannel,
    PeerStream,
    PeerStreamClosed,
    PeerUnavailableError,
    ProtocolError,
)
from stackemic.mesh.framing import (
    CLOSE_GOING_AWAY,
    CLOSE_INTERNAL,
    CLOSE_NORMAL,
    CLOSE_POLICY,
    FRAME_HEAD,
    MAX_HEAD_BYTES,
    read_frame,
)
from stackemic.mesh.protocol import (
    check_head,
    check_stream_answer,
    encode_stream_accept,
    encode_stream_open,
)
from stackemic.runtime.serve.execution.websocket import WebSocketRouteExecutor
from stackemic.transport.streaming import encode_sse
from stackemic.websocket.connection import WebSocketConnection

from .peer_websocket import PeerWebSocketTransport
from .rpc import (
    ExposedRoute,
    PeerSession,
    _failure,
    exposed_for,
    peer_execution_request,
    refuse,
    route_kind,
)

if TYPE_CHECKING:
    from stackemic.mesh import Certificate

    from .runtime import NetworkRuntime


class PeerStreamService:
    """Server side of route streams; also the ``StreamRouter`` of every peer connection."""

    def __init__(self, runtime: "NetworkRuntime") -> None:
        self._runtime = runtime
        self._websocket: WebSocketRouteExecutor | None = None
        self._served: dict[str, set[PeerChannel]] = {}

    def start(self) -> None:
        app = self._runtime.app
        executor = app._executor
        self._websocket = WebSocketRouteExecutor(
            app.config,
            executor.bindings,
            app_ref=app,
            route_executor=executor,
            runtime_status=lambda: app.runtime_state.status,
        )

    def _channel(self, session: PeerSession, stream: PeerStream, *, idle: bool) -> PeerChannel:
        config = self._runtime.config
        served = self._served.setdefault(session.node_id, set())

        def closed(channel: PeerChannel) -> None:
            served.discard(channel)
            if not served and self._served.get(session.node_id) is served:
                del self._served[session.node_id]

        channel = PeerChannel(
            stream,
            node_id=session.node_id,
            max_bytes=config.max_message_bytes,
            path=session.connection.path,
            idle_timeout=config.stream_idle_timeout_seconds if idle else None,
            on_close=closed,
        )
        served.add(channel)
        return channel

    async def close_node(self, node_id: str, code: int, reason: str) -> None:
        """Close every route stream that this node serves to, or opened at, the node."""

        channels = [
            *self._served.get(node_id, ()),
            *(channel for channel in self._runtime.channels if channel.node_id == node_id),
        ]
        for channel in channels:
            with contextlib.suppress(NetworkError):
                await channel.close(code, reason)

    async def serve(self, session: PeerSession, stream: PeerStream, head: dict[str, Any]) -> None:
        kind, stream_id = check_head(head)
        if kind == "service":
            await self._runtime.services.serve(session, stream, stream_id, head)
            return
        try:
            entry, certificate = exposed_for(self._runtime.exposed, session, head.get("route"))
            payload = head.get("payload", {})
            if not isinstance(payload, dict):
                raise ProtocolError("payload must be an object")
            if entry.kind == "call":
                raise ProtocolError("route is not a stream; use call")
        except NetworkError as error:
            await refuse(stream, stream_id, error)
            return
        scope = (
            tenant_scope(certificate.tenant)
            if certificate.tenant is not None
            else contextlib.nullcontext()
        )
        with scope:
            if entry.kind == "websocket":
                await self._serve_websocket(session, stream, stream_id, entry, certificate, payload)
            else:
                await self._serve_events(session, stream, stream_id, entry, certificate, payload)

    async def _serve_events(
        self,
        session: PeerSession,
        stream: PeerStream,
        stream_id: str,
        entry: ExposedRoute,
        certificate: "Certificate",
        payload: dict[str, Any],
    ) -> None:
        result = await self._runtime.app._executor.execute(
            peer_execution_request(entry.route, certificate, payload)
        )
        if isinstance(result, ExecutionResult):
            await refuse(stream, stream_id, _failure(result))
            return
        chunks = result.chunks
        frames = encode_sse(chunks)
        try:
            await stream.send(encode_stream_accept(stream_id))
        except NetworkError:
            await _close_chunks(chunks)
            return
        # The client of a streaming route never sends, so its silence is not idleness.
        channel = self._channel(session, stream, idle=False)

        async def pump() -> None:
            try:
                async for frame in frames:
                    await channel.send_text(frame)
            except PeerStreamClosed:
                return
            except NetworkError:
                return
            except asyncio.CancelledError:
                raise
            except Exception as error:
                await channel.close(CLOSE_INTERNAL, type(error).__name__)
                return
            await channel.close(CLOSE_NORMAL)

        async def watch() -> None:
            try:
                await channel.receive()
            except NetworkError:
                return
            await channel.close(CLOSE_POLICY, "stream routes take no messages")

        tasks = [asyncio.create_task(pump()), asyncio.create_task(watch())]
        try:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            await _close_chunks(frames)
            await _close_chunks(chunks)

    async def _serve_websocket(
        self,
        session: PeerSession,
        stream: PeerStream,
        stream_id: str,
        entry: ExposedRoute,
        certificate: "Certificate",
        payload: dict[str, Any],
    ) -> None:
        assert self._websocket is not None
        transport = PeerWebSocketTransport(
            stream,
            stream_id=stream_id,
            payload=payload,
            make_channel=lambda raw: self._channel(session, raw, idle=True),
        )
        connection = WebSocketConnection(transport)
        outcome = await self._websocket.execute(
            peer_execution_request(entry.route, certificate, {}), connection
        )
        if not transport.accepted:
            if outcome is not None:
                await transport.refuse(outcome.code, outcome.reason)
            else:
                await transport.refuse(CLOSE_INTERNAL, "handler returned before accept")
        elif outcome is not None:
            await connection.close(code=outcome.code, reason=outcome.reason)
        else:
            channel = transport.channel
            if channel is not None and not channel.closed:
                await channel.close(CLOSE_NORMAL)


async def _close_chunks(chunks: Any) -> None:
    aclose = getattr(chunks, "aclose", None)
    if aclose is not None:
        with contextlib.suppress(Exception):
            await aclose()


async def open_route_stream(
    runtime: "NetworkRuntime", node_id: str, route: Any, payload: Mapping[str, Any]
) -> PeerChannel:
    """Open a stream to an exposed streaming or WebSocket route of another node."""

    if route_kind(route) == "call":
        raise ValueError(f"{route.id} is not a stream route; use call")
    if node_id == runtime.node_id:
        raise ValueError("node_id is this node; run the endpoint locally")
    session = await runtime.peers.connect(node_id)
    config = runtime.config
    stream_id, head = encode_stream_open("stream", {"route": route.id, "payload": dict(payload)})
    stream = await session.connection.open_stream()
    try:
        await stream.send(head)
        async with asyncio.timeout(config.rpc_timeout_seconds):
            frame = await read_frame(stream, max_bytes=MAX_HEAD_BYTES)
    except asyncio.TimeoutError as error:
        await stream.reset(CLOSE_GOING_AWAY)
        raise PeerUnavailableError(f"peer did not open {route.id} in time") from error
    if frame is None or frame[0] != FRAME_HEAD:
        raise ProtocolError("stream answer is malformed")
    try:
        check_stream_answer(frame[1], stream_id=stream_id)
    except PeerCallError as error:
        raise runtime.peers.explain_refusal(node_id, error) from error

    def release() -> None:
        session.holds -= 1

    def closed_channel(closed: PeerChannel) -> None:
        runtime.channels.discard(closed)
        release()

    channel = PeerChannel(
        stream,
        node_id=node_id,
        max_bytes=config.max_message_bytes,
        path=session.connection.path,
        idle_timeout=config.stream_idle_timeout_seconds,
        on_close=closed_channel,
    )
    session.holds += 1
    runtime.channels.add(channel)
    return channel


__all__ = ["PeerStreamService", "open_route_stream"]
