"""``Iroh``: a ``PeerTransportProvider`` over iroh QUIC with NAT hole punching and relays."""

from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass
from typing import Any, Callable, Coroutine, Literal, Sequence

import iroh
from stackemic.mesh import (
    PeerAddress,
    PeerConnection,
    PeerEndpoint,
    PeerStream,
    PeerStreamClosed,
    PeerUnavailableError,
    ProtocolError,
)
from stackemic.mesh.errors import NetworkConfigError, NetworkError
from stackemic.mesh.framing import close_text
from stackemic.mesh.transport import MAX_BI_STREAMS

from ._release import release_outside_the_collector

logger = logging.getLogger("stackemic.network.iroh")

# How long ``bind`` waits for the home relay before it returns without one.
ONLINE_TIMEOUT_SECONDS = 15.0


def _unavailable(error: BaseException, action: str) -> PeerUnavailableError:
    return PeerUnavailableError(f"iroh {action} failed: {error!r}")


_CODE = re.compile(r"^(Reset|Stopped)\((\d+)\)$")


def _stream_error(error: BaseException, action: str) -> NetworkError:
    # ``IrohError.message`` is a method of the binding; fall back to the text of the error.
    accessor = getattr(error, "message", None)
    try:
        message = str(accessor() if callable(accessor) else accessor or "") or str(error)
    except Exception:
        message = str(error)
    match = _CODE.match(message)
    if match is not None:
        word = "reset" if match.group(1) == "Reset" else "stopped"
        return PeerStreamClosed(int(match.group(2)), word)
    if message.startswith("FinishedEarly"):
        return ProtocolError("stream ended inside a frame")
    if message.startswith("TooLong"):
        return ProtocolError("message exceeds the size limit")
    return _unavailable(error, action)


class _Calls:
    """The native calls that wait on one half of a stream.

    iroh-ffi holds the lock of the half during the whole call, and the call that ends the half needs
    the same lock. ``end`` cancels the calls that wait, so that they release the lock.
    """

    def __init__(self, word: str) -> None:
        self._word = word
        self._code: int | None = None
        self._waiting: set[asyncio.Task[Any]] = set()

    async def run(
        self, action: str, call: Callable[..., Coroutine[Any, Any, Any]], *args: Any
    ) -> Any:
        if self._code is not None:
            raise PeerStreamClosed(self._code, self._word)
        caller = asyncio.current_task()
        cancels = caller.cancelling() if caller is not None else 0
        task = asyncio.create_task(call(*args))
        self._waiting.add(task)
        try:
            return await task
        except asyncio.CancelledError:
            # The cancellation of the caller wins over an end of the stream at the same moment.
            if self._code is None or (caller is not None and caller.cancelling() > cancels):
                raise
            raise PeerStreamClosed(self._code, self._word) from None
        except iroh.IrohError as error:
            raise _stream_error(error, action) from error
        finally:
            self._waiting.discard(task)

    def end(self, code: int) -> None:
        if self._code is None:
            self._code = code
        for task in self._waiting:
            task.cancel()


class _IrohStream:
    def __init__(self, stream: Any) -> None:
        self._send = stream.send()
        self._recv = stream.recv()
        self._sends = _Calls("reset")
        self._reads = _Calls("stopped")

    async def send(self, data: bytes) -> None:
        await self._sends.run("write", self._send.write_all, bytes(data))

    async def finish(self) -> None:
        try:
            await self._send.finish()
        except iroh.IrohError as error:
            raise _stream_error(error, "finish") from error

    async def read(self, limit: int) -> bytes:
        return bytes(await self._reads.run("read", self._recv.read, limit))

    async def read_exact(self, size: int) -> bytes:
        return bytes(await self._reads.run("read", self._recv.read_exact, size))

    async def reset(self, code: int) -> None:
        self._sends.end(code)
        try:
            await self._send.reset(code)
        except iroh.IrohError:
            pass

    async def stop(self, code: int) -> None:
        self._reads.end(code)
        try:
            await self._recv.stop(code)
        except iroh.IrohError:
            pass


class _IrohConnection:
    def __init__(self, connection: Any, alpn: bytes) -> None:
        self._connection = connection
        self.alpn = alpn
        self.remote_node_id = str(connection.remote_id())
        try:
            connection.set_max_concurrent_bi_streams(MAX_BI_STREAMS)
        except iroh.IrohError:
            pass

    def path(self) -> Literal["direct", "relay", "local", "unknown"]:
        try:
            paths = self._connection.paths()
        except iroh.IrohError:
            return "unknown"
        for snapshot in paths:
            if snapshot.is_selected:
                return "relay" if snapshot.is_relay else "direct"
        return "unknown"

    def rtt_ms(self) -> int | None:
        try:
            value = self._connection.rtt()
        except iroh.IrohError:
            return None
        return None if value is None else int(value)

    async def open_stream(self) -> PeerStream:
        try:
            return _IrohStream(await self._connection.open_bi())
        except iroh.IrohError as error:
            raise _unavailable(error, "open_bi") from error

    async def accept_stream(self) -> PeerStream:
        try:
            return _IrohStream(await self._connection.accept_bi())
        except iroh.IrohError as error:
            raise _unavailable(error, "accept_bi") from error

    async def close(self, code: int, reason: str) -> None:
        try:
            self._connection.close(code, close_text(code, reason).encode("utf-8"))
        except iroh.IrohError:
            pass

    async def wait_closed(self) -> str:
        try:
            return str(await self._connection.closed())
        except iroh.IrohError as error:
            return str(error)


class _IrohEndpoint:
    def __init__(self, endpoint: Any, relays: tuple[str, ...] = ()) -> None:
        self._endpoint = endpoint
        self._relays = relays
        self.node_id = str(endpoint.id())
        self._accepted: asyncio.Queue[_IrohConnection | None] = asyncio.Queue()
        self._tasks: set[asyncio.Task[None]] = set()
        self._closed = False
        self._spawn(self._accept_incoming())

    def _spawn(self, coroutine: Any) -> None:
        task = asyncio.create_task(coroutine)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def address(self) -> PeerAddress:
        address = self._endpoint.addr()
        return PeerAddress(self.node_id, address.relay_url(), tuple(address.direct_addresses()))

    async def connect(self, address: PeerAddress, alpn: bytes) -> PeerConnection:
        # An address learned before its node reached a relay names none. Without a relay a dial
        # cannot cross a NAT, and the nodes of one network share their relays, so the first relay
        # of this transport is the hint then.
        relay = (
            address.relay_url
            if address.relay_url in self._relays
            else (self._relays[0] if self._relays else None)
        )
        target = iroh.EndpointAddr(
            iroh.EndpointId.from_string(address.node_id),
            relay,
            list(address.direct_addresses),
        )
        try:
            connection = await self._endpoint.connect(target, alpn)
        except iroh.IrohError as error:
            raise _unavailable(error, "connect") from error
        return _IrohConnection(connection, alpn)

    async def _accept_incoming(self) -> None:
        # Handshakes complete concurrently so one slow peer cannot block the others.
        while True:
            try:
                incoming = await self._endpoint.accept_next()
            except iroh.IrohError:
                incoming = None
            if incoming is None:
                self._accepted.put_nowait(None)
                return
            self._spawn(self._handshake(incoming))

    async def _handshake(self, incoming: Any) -> None:
        try:
            accepting = await incoming.accept()
            alpn = bytes(await accepting.alpn())
            connection = await accepting.connect()
        except iroh.IrohError as error:
            logger.debug("incoming iroh connection failed: %s", error)
            return
        self._accepted.put_nowait(_IrohConnection(connection, alpn))

    async def accept(self) -> PeerConnection | None:
        if self._closed and self._accepted.empty():
            return None
        connection = await self._accepted.get()
        if connection is None:
            self._accepted.put_nowait(None)
        return connection

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._accepted.put_nowait(None)
        for task in tuple(self._tasks):
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        try:
            await self._endpoint.close()
        except iroh.IrohError:
            pass


@dataclass(frozen=True)
class Iroh:
    """iroh peer transport.

    ``relays`` are ``https://`` URLs of self-hosted ``iroh-relay`` servers. An empty
    ``relays`` tuple is allowed only with ``bind_address`` (direct local testing).

    ``allow_insecure_relays=True`` also accepts ``http://`` relay URLs, for tests and closed
    networks only. Peer traffic stays end-to-end encrypted by QUIC between the node keys
    whatever the relay transport is; relay TLS protects only the metadata between a node and
    its relay (which node IDs talk, when, and how much).
    """

    relays: tuple[str, ...] = ()
    bind_address: str | None = None
    name: str = "iroh"
    allow_insecure_relays: bool = False

    def __post_init__(self) -> None:
        relays = tuple(self.relays)
        schemes = ("https://", "http://") if self.allow_insecure_relays else ("https://",)
        for relay in relays:
            if not isinstance(relay, str) or not relay.startswith(schemes):
                raise NetworkConfigError(
                    f"iroh relay must be an {' or '.join(schemes)} URL: {relay!r}"
                )
        if not relays and self.bind_address is None:
            raise NetworkConfigError(
                "Iroh needs at least one relay, or bind_address for local testing"
            )
        object.__setattr__(self, "relays", relays)

    def address_for(self, node_id: str) -> PeerAddress:
        """Dialable address for a node that is not bound in this process (offline invites)."""

        return PeerAddress(node_id, self.relays[0] if self.relays else None, ())

    async def bind(self, *, secret_key: bytes, alpns: Sequence[bytes]) -> PeerEndpoint:
        release_outside_the_collector()
        builder = iroh.EndpointBuilder()
        builder.apply_minimal()
        builder.secret_key(bytes(secret_key))
        builder.relay_mode(
            iroh.RelayMode.custom_from_urls(list(self.relays))
            if self.relays
            else iroh.RelayMode.disabled()
        )
        builder.alpns([bytes(alpn) for alpn in alpns])
        if self.bind_address is not None:
            builder.bind_addr(self.bind_address)
        try:
            endpoint = await builder.bind()
        except iroh.IrohError as error:
            raise PeerUnavailableError(f"iroh bind failed: {error}") from error
        if self.relays:
            # The home relay enters the endpoint address only once the endpoint reaches it, and
            # the address this node advertises in its hello must name it: a peer on another
            # network can dial back only through the relay.
            try:
                async with asyncio.timeout(ONLINE_TIMEOUT_SECONDS):
                    await endpoint.online()
            except (asyncio.TimeoutError, iroh.IrohError) as error:
                logger.warning("iroh endpoint reached no relay in time: %r", error)
        return _IrohEndpoint(endpoint, self.relays)


__all__ = ["Iroh"]
