"""In-process peer transport with partition control, for tests and single-process demos."""

from __future__ import annotations

import asyncio
from typing import Literal, Sequence

from .errors import PeerStreamClosed, PeerUnavailableError, ProtocolError
from .framing import CLOSE_GOING_AWAY, close_text
from .identity import public_id
from .transport import PeerAddress, PeerConnection, PeerEndpoint, PeerStream

LOCAL_STREAM_WINDOW = 64
_FINISHED = object()


class _LocalStream:
    def __init__(self, connection: "_LocalConnection") -> None:
        self._connection = connection
        self._peer: _LocalStream | None = None
        # Bounded inbox: a sender waits when LOCAL_STREAM_WINDOW chunks wait (backpressure).
        self._inbox: asyncio.Queue[object] = asyncio.Queue(maxsize=LOCAL_STREAM_WINDOW)
        self._buffer = b""
        self._ended = False
        self._broken = False
        # Control state wakes a blocked reader or writer: a reset or a stop of either side, a broken
        # connection. A reset wins over queued data, as a QUIC reset discards unread data; a
        # broken connection fails a read only after the data it already carried.
        self._read_error: Exception | None = None
        self._write_error: Exception | None = None
        self._read_signal = asyncio.Event()
        self._write_signal = asyncio.Event()

    def _check_writable(self) -> None:
        if self._write_error is not None:
            raise self._write_error
        if self._connection.closed or self._peer is None:
            raise PeerUnavailableError("connection is closed")

    async def _put(self, item: object) -> None:
        self._check_writable()
        assert self._peer is not None
        inbox = self._peer._inbox
        if not inbox.full():
            inbox.put_nowait(item)
            return
        put = asyncio.ensure_future(inbox.put(item))
        wake = asyncio.ensure_future(self._write_signal.wait())
        try:
            await asyncio.wait({put, wake}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in (put, wake):
                if not task.done():
                    task.cancel()
        if not put.done() or put.cancelled():
            self._check_writable()
            raise PeerUnavailableError("connection is closed")

    async def send(self, data: bytes) -> None:
        await self._put(bytes(data))

    async def finish(self) -> None:
        await self._put(_FINISHED)

    async def read(self, limit: int) -> bytes:
        if limit <= 0:
            return b""
        while not self._buffer:
            if self._read_error is not None:
                raise self._read_error
            if self._ended:
                return b""
            if not self._inbox.empty():
                item = self._inbox.get_nowait()
            elif self._broken:
                # A closed connection delivers what it already carried, then fails.
                raise PeerUnavailableError("connection is closed")
            else:
                get = asyncio.ensure_future(self._inbox.get())
                wake = asyncio.ensure_future(self._read_signal.wait())
                try:
                    await asyncio.wait({get, wake}, return_when=asyncio.FIRST_COMPLETED)
                finally:
                    for task in (get, wake):
                        if not task.done():
                            task.cancel()
                if self._read_error is not None:
                    raise self._read_error
                if not get.done() or get.cancelled():
                    continue
                item = get.result()
            if item is _FINISHED:
                self._ended = True
                return b""
            assert isinstance(item, bytes)
            self._buffer = item
        chunk, self._buffer = self._buffer[:limit], self._buffer[limit:]
        return chunk

    async def read_exact(self, size: int) -> bytes:
        out = b""
        while len(out) < size:
            chunk = await self.read(size - len(out))
            if not chunk:
                raise ProtocolError("stream ended inside a frame")
            out += chunk
        return out

    async def reset(self, code: int) -> None:
        peer = self._peer
        self._write_error = PeerStreamClosed(code, "reset")
        self._write_signal.set()
        if peer is not None and peer._read_error is None:
            peer._read_error = PeerStreamClosed(code, "reset")
            peer._read_signal.set()

    async def stop(self, code: int) -> None:
        peer = self._peer
        if self._read_error is None:
            self._read_error = PeerStreamClosed(code, "stopped")
        self._read_signal.set()
        if peer is not None and peer._write_error is None:
            peer._write_error = PeerStreamClosed(code, "stopped")
            peer._write_signal.set()

    def _break(self) -> None:
        self._broken = True
        self._read_signal.set()
        self._write_signal.set()


class _LocalConnection:
    def __init__(self, local: str, remote: str, alpn: bytes) -> None:
        self.node_id = local
        self.remote_node_id = remote
        self.alpn = alpn
        self.closed = False
        self._peer: _LocalConnection | None = None
        self._incoming: asyncio.Queue[_LocalStream | None] = asyncio.Queue()
        self._streams: list[_LocalStream] = []
        self._closed_future: asyncio.Future[str] | None = None
        self._reason = ""

    def path(self) -> Literal["direct", "relay", "local", "unknown"]:
        return "local"

    def rtt_ms(self) -> int | None:
        return 0

    async def open_stream(self) -> PeerStream:
        peer = self._peer
        if self.closed or peer is None or peer.closed:
            raise PeerUnavailableError("connection is closed")
        mine, theirs = _LocalStream(self), _LocalStream(peer)
        mine._peer, theirs._peer = theirs, mine
        self._streams.append(mine)
        peer._streams.append(theirs)
        peer._incoming.put_nowait(theirs)
        return mine

    async def accept_stream(self) -> PeerStream:
        if self.closed:
            raise PeerUnavailableError("connection is closed")
        stream = await self._incoming.get()
        if stream is None:
            raise PeerUnavailableError("connection is closed")
        return stream

    def _mark_closed(self, reason: str) -> None:
        if self.closed:
            return
        self.closed = True
        self._reason = reason
        self._incoming.put_nowait(None)
        for stream in self._streams:
            stream._break()
        if self._closed_future is not None and not self._closed_future.done():
            self._closed_future.set_result(reason)

    async def close(self, code: int, reason: str) -> None:
        text = close_text(code, reason)
        peer = self._peer
        self._mark_closed(text)
        if peer is not None:
            peer._mark_closed(text)

    async def wait_closed(self) -> str:
        if self.closed:
            return self._reason
        if self._closed_future is None:
            self._closed_future = asyncio.get_running_loop().create_future()
        return await asyncio.shield(self._closed_future)


class _LocalEndpoint:
    def __init__(self, network: "LocalNetwork", node_id: str, alpns: Sequence[bytes]) -> None:
        self._network = network
        self.node_id = node_id
        self._alpns = frozenset(alpns)
        self._accepting: asyncio.Queue[_LocalConnection | None] = asyncio.Queue()
        self.closed = False
        self.connections: list[_LocalConnection] = []

    def address(self) -> PeerAddress:
        return PeerAddress(self.node_id, None, ())

    async def connect(self, address: PeerAddress, alpn: bytes) -> PeerConnection:
        target = self._network.endpoints.get(address.node_id)
        if (
            self.closed
            or target is None
            or target.closed
            or alpn not in target._alpns
            or self._network.is_partitioned(self.node_id, address.node_id)
        ):
            raise PeerUnavailableError("peer is unavailable")
        mine = _LocalConnection(self.node_id, target.node_id, alpn)
        theirs = _LocalConnection(target.node_id, self.node_id, alpn)
        mine._peer, theirs._peer = theirs, mine
        self.connections.append(mine)
        target.connections.append(theirs)
        target._accepting.put_nowait(theirs)
        return mine

    async def accept(self) -> PeerConnection | None:
        if self.closed:
            return None
        return await self._accepting.get()

    async def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        self._accepting.put_nowait(None)
        for connection in list(self.connections):
            await connection.close(CLOSE_GOING_AWAY, "endpoint closed")
        self._network.endpoints.pop(self.node_id, None)


class LocalNetwork:
    """Registry of in-process endpoints plus partition control."""

    def __init__(self) -> None:
        self.endpoints: dict[str, _LocalEndpoint] = {}
        self._partitions: set[frozenset[str]] = set()

    def is_partitioned(self, a: str, b: str) -> bool:
        return frozenset((a, b)) in self._partitions

    def partition(self, a: str, b: str) -> None:
        self._partitions.add(frozenset((a, b)))
        first, second = self.endpoints.get(a), self.endpoints.get(b)
        if first is None or second is None:
            return
        for connection in list(first.connections):
            if connection.remote_node_id == b and not connection.closed:
                connection._mark_closed("partitioned")
                if connection._peer is not None:
                    connection._peer._mark_closed("partitioned")

    def heal(self) -> None:
        self._partitions.clear()


class LocalTransport:
    name = "local"

    def __init__(self, network: LocalNetwork) -> None:
        self._network = network

    def address_for(self, node_id: str) -> PeerAddress:
        return PeerAddress(node_id, None, ())

    async def bind(self, *, secret_key: bytes, alpns: Sequence[bytes]) -> PeerEndpoint:
        node_id = public_id(secret_key)
        endpoint = _LocalEndpoint(self._network, node_id, alpns)
        self._network.endpoints[node_id] = endpoint
        return endpoint


__all__ = ["LocalNetwork", "LocalTransport"]
