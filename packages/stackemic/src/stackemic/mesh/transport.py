from __future__ import annotations

import ipaddress
import re
from dataclasses import dataclass
from typing import Any, Literal, Mapping, Protocol, Sequence

from .errors import NetworkConfigError

_NODE_ID = re.compile(r"^[0-9a-f]{64}$")


def validate_node_id(value: Any) -> str:
    if not isinstance(value, str) or not _NODE_ID.fullmatch(value):
        raise NetworkConfigError("node id must be 64 lowercase hex characters")
    return value


MAX_DIRECT_ADDRESSES = 32
MAX_DIRECT_ADDRESS_LENGTH = 256
MAX_RELAY_URL_LENGTH = 2048


def _valid_direct(value: str) -> bool:
    host, sep, port = value.rpartition(":")
    if not sep or not port.isdigit() or not 0 < int(port) < 65536:
        return False
    host = host[1:-1] if host.startswith("[") and host.endswith("]") else host
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return False
    return True


@dataclass(frozen=True)
class PeerAddress:
    node_id: str
    relay_url: str | None
    direct_addresses: tuple[str, ...]

    def __post_init__(self) -> None:
        validate_node_id(self.node_id)
        object.__setattr__(self, "direct_addresses", tuple(self.direct_addresses))

    def to_dict(self) -> dict[str, Any]:
        return {
            "node_id": self.node_id,
            "relay_url": self.relay_url,
            "direct_addresses": list(self.direct_addresses),
        }

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "PeerAddress":
        if not isinstance(value, Mapping):
            raise NetworkConfigError("peer address must be an object")
        relay = value.get("relay_url")
        direct = value.get("direct_addresses") or ()
        if relay is not None and (not isinstance(relay, str) or len(relay) > MAX_RELAY_URL_LENGTH):
            raise NetworkConfigError("peer address relay_url must be a short string or null")
        # Addresses come from peers and are stored and dialed, so their size is bounded.
        if (
            not isinstance(direct, (list, tuple))
            or len(direct) > MAX_DIRECT_ADDRESSES
            or not all(
                isinstance(item, str) and len(item) <= MAX_DIRECT_ADDRESS_LENGTH for item in direct
            )
        ):
            raise NetworkConfigError(
                f"peer address direct_addresses must be at most {MAX_DIRECT_ADDRESSES} short strings"
            )
        if relay is not None and not relay.startswith(("https://", "http://")):
            raise NetworkConfigError("peer address relay_url must be an http or https URL")
        if not all(_valid_direct(item) for item in direct):
            raise NetworkConfigError("peer address direct_addresses must be IP:port pairs")
        return cls(value.get("node_id"), relay, tuple(direct))  # type: ignore[arg-type]


MAX_BI_STREAMS = 128
# The largest Network.light_stream_budget: serve_connection keeps 32 of the MAX_BI_STREAMS
# bidirectional streams for requests (runtime/network/rpc.py MAX_CONCURRENT_STREAMS). Above this,
# QUIC makes the next stream open wait instead of a stream_limit refusal.
MAX_LIGHT_STREAM_BUDGET = 96


class PeerStream(Protocol):
    async def send(self, data: bytes) -> None: ...

    async def finish(self) -> None: ...

    async def read(self, limit: int) -> bytes:
        """Up to ``limit`` bytes; ``b""`` once the peer finished the stream."""
        ...

    async def read_exact(self, size: int) -> bytes:
        """Exactly ``size`` bytes; ``ProtocolError`` if the stream ends first."""
        ...

    async def reset(self, code: int) -> None:
        """Abort sending; the peer's reads raise ``PeerStreamClosed(code)``.

        It never waits for a ``send`` that waits: that ``send`` raises ``PeerStreamClosed(code)``.
        """
        ...

    async def stop(self, code: int) -> None:
        """Refuse further data; the peer's sends raise ``PeerStreamClosed(code)``.

        It never waits for a read that waits: that read raises ``PeerStreamClosed(code)``.
        """
        ...


class PeerConnection(Protocol):
    remote_node_id: str
    alpn: bytes

    def path(self) -> Literal["direct", "relay", "local", "unknown"]: ...

    def rtt_ms(self) -> int | None: ...

    async def open_stream(self) -> PeerStream: ...

    async def accept_stream(self) -> PeerStream: ...

    async def close(self, code: int, reason: str) -> None:
        """End the connection: the peer reads ``code`` and the text ``"<code> <reason>"``."""
        ...

    async def wait_closed(self) -> str: ...


class PeerEndpoint(Protocol):
    node_id: str

    def address(self) -> PeerAddress: ...

    async def connect(self, address: PeerAddress, alpn: bytes) -> PeerConnection: ...

    async def accept(self) -> PeerConnection | None: ...

    async def close(self) -> None: ...


class PeerTransportProvider(Protocol):
    name: str

    async def bind(self, *, secret_key: bytes, alpns: Sequence[bytes]) -> PeerEndpoint: ...


def is_peer_transport_provider(value: Any) -> bool:
    return callable(getattr(value, "bind", None)) and isinstance(getattr(value, "name", None), str)


__all__ = [
    "MAX_BI_STREAMS",
    "MAX_LIGHT_STREAM_BUDGET",
    "PeerAddress",
    "PeerConnection",
    "PeerEndpoint",
    "PeerStream",
    "PeerTransportProvider",
    "is_peer_transport_provider",
    "validate_node_id",
]
