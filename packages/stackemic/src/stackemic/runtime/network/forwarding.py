"""Service forwarding: loopback TCP services of one node reached through peer streams."""

from __future__ import annotations

import asyncio
import contextlib
import errno
import logging
import os
import socket
from pathlib import Path
from typing import TYPE_CHECKING, Any

from stackemic.mesh import (
    NetworkError,
    PeerCallError,
    PeerStream,
    PeerUnauthorizedError,
    ProtocolError,
)
from stackemic.mesh.framing import (
    CLOSE_INTERNAL,
    FRAME_BYTES,
    FRAME_HEAD,
    MAX_HEAD_BYTES,
    encode_frame,
    read_frame,
)
from stackemic.mesh.loop import run_on_loop
from stackemic.mesh.protocol import (
    check_stream_answer,
    encode_stream_accept,
    encode_stream_open,
)

from .rpc import PeerSession, holding, refuse

if TYPE_CHECKING:
    from .runtime import NetworkRuntime

logger = logging.getLogger("stackemic.network")

SERVICE_CHUNK_BYTES = 64 * 1024


async def pump_socket_to_stream(reader: asyncio.StreamReader, stream: PeerStream) -> None:
    while True:
        data = await reader.read(SERVICE_CHUNK_BYTES)
        if not data:
            await stream.finish()
            return
        await stream.send(encode_frame(FRAME_BYTES, data))


async def pump_stream_to_socket(stream: PeerStream, writer: asyncio.StreamWriter) -> None:
    while True:
        frame = await read_frame(stream, max_bytes=SERVICE_CHUNK_BYTES)
        if frame is None:
            if writer.can_write_eof():
                writer.write_eof()
            return
        if frame[0] != FRAME_BYTES:
            raise ProtocolError("a service stream carries only bytes frames")
        writer.write(frame[1])
        await writer.drain()


async def tunnel(
    stream: PeerStream, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
) -> None:
    """Copy both ways until both directions end; any error aborts both sides."""

    tasks = [
        asyncio.create_task(pump_socket_to_stream(reader, stream)),
        asyncio.create_task(pump_stream_to_socket(stream, writer)),
    ]
    try:
        for task in asyncio.as_completed(tasks):
            await task
    except (NetworkError, OSError, ConnectionError):
        await stream.reset(CLOSE_INTERNAL)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        writer.close()
        with contextlib.suppress(OSError, ConnectionError):
            await writer.wait_closed()


class ServiceGateway:
    """Server side of service streams: one loopback TCP connection per stream."""

    def __init__(self, runtime: "NetworkRuntime") -> None:
        self._runtime = runtime

    async def serve(
        self, session: PeerSession, stream: PeerStream, stream_id: str, head: dict[str, Any]
    ) -> None:
        certificate = session.certificate
        name = head.get("service")
        service = self._runtime.config.services.get(name) if isinstance(name, str) else None
        try:
            if (
                certificate is None
                or service is None
                or not set(service.permissions) & set(certificate.permissions)
            ):
                raise PeerUnauthorizedError("service is not available to this node")
            if certificate.tenant is not None and certificate.tenant not in service.tenants:
                raise PeerUnauthorizedError("service is not available to this tenant")
            try:
                async with asyncio.timeout(self._runtime.config.rpc_timeout_seconds):
                    reader, writer = await asyncio.open_connection(service.host, service.port)
            except (OSError, asyncio.TimeoutError) as error:
                raise PeerCallError(
                    "service_unavailable", f"service {name} did not accept: {error}", 503
                ) from error
        except NetworkError as error:
            await refuse(stream, stream_id, error)
            return
        try:
            await stream.send(encode_stream_accept(stream_id))
        except NetworkError:
            writer.close()
            raise
        await tunnel(stream, reader, writer)


class PeerForward:
    """A local listener whose connections reach a service of another node.

    The listener runs on the loop of the node network; ``close`` from another loop runs there.
    """

    def __init__(self, runtime: "NetworkRuntime", node_id: str, service: str) -> None:
        self._loop = asyncio.get_running_loop()
        self._runtime = runtime
        self.node_id = node_id
        self.service = service
        self._server: asyncio.AbstractServer | None = None
        self._connections: set[asyncio.Task[None]] = set()
        self.port: int | None = None
        self.unix_path: Path | None = None

    @property
    def address(self) -> str:
        return str(self.unix_path) if self.unix_path is not None else f"127.0.0.1:{self.port}"

    async def start(
        self, *, port: int, unix_path: Path | None, allow_local_users: bool = False
    ) -> None:
        if unix_path is None and not allow_local_users:
            raise ValueError(
                "a TCP forward is open to every local user; pass allow_local_users=True or use unix_path"
            )
        if unix_path is not None:
            if os.name == "nt":
                raise ValueError("unix_path needs a POSIX system")
            if unix_path.exists():
                raise FileExistsError(str(unix_path))
            # Bound and made private before it listens: no other OS user may ever connect.
            listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            try:
                try:
                    listener.bind(str(unix_path))
                except OSError as error:
                    if error.errno == errno.EADDRINUSE:
                        raise FileExistsError(str(unix_path)) from error
                    raise
                try:
                    os.chmod(unix_path, 0o600)
                    self._server = await asyncio.start_unix_server(self._accept, sock=listener)
                except BaseException:
                    unix_path.unlink(missing_ok=True)
                    raise
            except BaseException:
                listener.close()
                raise
            self.unix_path = unix_path
            return
        self._server = await asyncio.start_server(self._accept, host="127.0.0.1", port=port)
        self.port = int(self._server.sockets[0].getsockname()[1])

    async def _accept(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.current_task()
        assert task is not None
        self._connections.add(task)
        try:
            try:
                session, stream = await self._open()
            except (NetworkError, asyncio.TimeoutError) as error:
                logger.warning("forward to %s/%s failed: %s", self.node_id, self.service, error)
                writer.close()
                return
            with holding(session):
                await tunnel(stream, reader, writer)
        finally:
            self._connections.discard(task)

    async def _open(self) -> tuple[PeerSession, PeerStream]:
        runtime = self._runtime
        session = await runtime.peers.connect(self.node_id)
        stream_id, head = encode_stream_open("service", {"service": self.service})
        stream = await session.connection.open_stream()
        try:
            await stream.send(head)
            async with asyncio.timeout(runtime.config.rpc_timeout_seconds):
                frame = await read_frame(stream, max_bytes=MAX_HEAD_BYTES)
            if frame is None or frame[0] != FRAME_HEAD:
                raise ProtocolError("service answer is malformed")
            check_stream_answer(frame[1], stream_id=stream_id)
        except BaseException:
            await stream.reset(CLOSE_INTERNAL)
            raise
        return session, stream

    async def close(self) -> None:
        await run_on_loop(self._loop, self._close)

    async def _close(self) -> None:
        server, self._server = self._server, None
        if server is None:
            return
        server.close()
        for task in tuple(self._connections):
            task.cancel()
        await asyncio.gather(*self._connections, return_exceptions=True)
        await server.wait_closed()
        if self.unix_path is not None:
            self.unix_path.unlink(missing_ok=True)
        self._runtime.forwards.discard(self)

    async def __aenter__(self) -> "PeerForward":
        return self

    async def __aexit__(self, *_: Any) -> None:
        await self.close()


__all__ = ["PeerForward", "SERVICE_CHUNK_BYTES", "ServiceGateway", "tunnel"]
