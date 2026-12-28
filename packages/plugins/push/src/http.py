"""The HTTP client of the push transports, and the guard against private addresses."""

from __future__ import annotations

import asyncio
import ipaddress
import socket
from typing import Callable
from urllib.parse import urlsplit

import httpx


def _default_factory() -> httpx.AsyncBaseTransport:
    return httpx.AsyncHTTPTransport(retries=0)


#: Makes the transport of one request. Tests replace it with an ``httpx.MockTransport``.
TRANSPORT_FACTORY: Callable[[], httpx.AsyncBaseTransport] = _default_factory


#: IPv6 forms that carry an IPv4 address. A gateway can translate it to a private address.
_NAT64 = ipaddress.ip_network("64:ff9b::/96")
_EMBEDDED = tuple(
    map(ipaddress.ip_network, ("::/96", "::ffff:0:0:0/96", "64:ff9b:1::/48", "fec0::/10"))
)


def is_public(text: str) -> bool:
    """Whether ``text`` is a globally routable unicast address.

    This refuses private, loopback, link-local, shared (100.64.0.0/10), reserved, and unspecified
    addresses, also inside an IPv6 address.
    """

    address = ipaddress.ip_address(text.split("%")[0])
    if isinstance(address, ipaddress.IPv6Address):
        if address in _NAT64:
            address = ipaddress.IPv4Address(int(address) & 0xFFFFFFFF)
        elif any(address in network for network in _EMBEDDED):
            return False
    return address.is_global and not address.is_multicast


async def public_address(host: str) -> str:
    """The first address of ``host``; ``ValueError`` when any address is not public."""

    infos = await asyncio.get_running_loop().getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    addresses = [str(info[4][0]) for info in infos]
    if not addresses:
        raise ValueError("push endpoint does not resolve")
    if not all(map(is_public, addresses)):
        raise ValueError("push endpoint resolves to a private address")
    return addresses[0]


async def post(
    url: str,
    *,
    headers: dict[str, str],
    content: bytes,
    guard: bool,
    timeout: float = 30.0,
) -> httpx.Response:
    """POST ``content``. With ``guard``, send to the checked IP, so a second lookup cannot change it."""

    target, send_headers, extensions = url, dict(headers), {}
    if guard and TRANSPORT_FACTORY is _default_factory:
        parts = urlsplit(url)
        host = parts.hostname or ""
        address = await public_address(host)
        literal = f"[{address}]" if ":" in address else address
        port = f":{parts.port}" if parts.port else ""
        target = parts._replace(netloc=f"{literal}{port}").geturl()
        send_headers["Host"] = parts.netloc
        extensions = {"sni_hostname": host}
    elif guard:
        await _check_literal(url)
    async with httpx.AsyncClient(transport=TRANSPORT_FACTORY(), timeout=timeout) as client:
        request = client.build_request(
            "POST", target, headers=send_headers, content=content, extensions=extensions
        )
        return await client.send(request)


async def _check_literal(url: str) -> None:
    """With a replaced transport, still refuse an endpoint that names a private address."""

    host = urlsplit(url).hostname or ""
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return
    if not is_public(host):
        raise ValueError("push endpoint resolves to a private address")


async def get(url: str, *, timeout: float = 5.0) -> httpx.Response:
    """GET ``url`` (the health probe of a relay)."""

    async with httpx.AsyncClient(transport=TRANSPORT_FACTORY(), timeout=timeout) as client:
        return await client.get(url)
