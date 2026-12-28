"""Web Push (RFC 8030) with VAPID (RFC 8292), for relays that also serve browsers."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import ipaddress
import json
import socket
import time
from pathlib import Path
from typing import Any, Callable
from urllib.parse import SplitResult, urlsplit
from urllib.request import getproxies, proxy_bypass

import httpx
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature

from .config import RelayConfig
from .results import ACCEPTED, GONE, Result, invalid, unavailable


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


#: IPv6 forms that carry an IPv4 address. A gateway can translate it to a private address.
_NAT64 = ipaddress.ip_network("64:ff9b::/96")
_EMBEDDED = tuple(
    map(ipaddress.ip_network, ("::/96", "::ffff:0:0:0/96", "64:ff9b:1::/48", "fec0::/10"))
)


def _public(text: str) -> bool:
    address = ipaddress.ip_address(text.split("%")[0])
    if isinstance(address, ipaddress.IPv6Address):
        if address in _NAT64:
            address = ipaddress.IPv4Address(int(address) & 0xFFFFFFFF)
        elif any(address in network for network in _EMBEDDED):
            return False
    return address.is_global and not address.is_multicast


def check_endpoint(endpoint: str) -> SplitResult:
    """The parts of ``endpoint``. ``ValueError`` unless it is an https URL of a public host.

    The caller chooses the endpoint. Without this check, a caller could make the relay send
    requests to the private network of its host.
    """

    parts = urlsplit(endpoint)
    host = parts.hostname
    if parts.scheme != "https" or not host or parts.username is not None:
        raise ValueError("the endpoint must be an https URL without credentials")
    _ = parts.port  # An invalid port raises ValueError.
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return parts
    if not _public(host):
        raise ValueError("the endpoint must have a public address")
    return parts


def _environment_proxy() -> str | None:
    """The proxy that the environment names for https requests. ``ValueError`` if it is unusable."""

    proxies = getproxies()
    proxy = proxies.get("https") or proxies.get("all")
    if not proxy:
        return None
    if "://" not in proxy:
        proxy = f"http://{proxy}"
    try:
        httpx.AsyncHTTPTransport(proxy=proxy)
    except (ValueError, ImportError, httpx.InvalidURL) as exc:
        raise ValueError(
            f"The relay cannot use the proxy of HTTPS_PROXY or ALL_PROXY: {exc}"
        ) from exc
    return proxy


def _bypasses_proxy(parts: SplitResult) -> bool:
    """Whether NO_PROXY names the host of the endpoint, with or without its port."""

    host = str(parts.hostname)
    literal = f"[{host}]" if ":" in host else host
    return bool(proxy_bypass(host) or proxy_bypass(f"{literal}:{parts.port or 443}"))


async def checked_by_name(endpoint: str) -> None:
    """The check of a request through a proxy, which looks up the name itself.

    TLS needs the name in such a request, so the address cannot be pinned. A name that this host
    cannot look up goes to the proxy, which must then keep its own network private.
    """

    try:
        await pinned(endpoint)
    except OSError:
        pass


async def pinned(endpoint: str) -> tuple[str, str, dict[str, str]]:
    """The URL with the checked address, its ``Host`` header, and the httpx extensions.

    The request names the address, so a second lookup cannot give a private one. TLS still
    checks the certificate against the name.
    """

    parts = check_endpoint(endpoint)
    name = str(parts.hostname)
    port = parts.port or 443
    infos = await asyncio.to_thread(socket.getaddrinfo, name, port, type=socket.SOCK_STREAM)
    addresses = [str(info[4][0]) for info in infos]
    if not addresses or not all(map(_public, addresses)):
        raise ValueError("the endpoint must have a public address")
    literal = f"[{addresses[0]}]" if ":" in addresses[0] else addresses[0]
    suffix = f":{parts.port}" if parts.port else ""
    url = parts._replace(netloc=f"{literal}{suffix}").geturl()
    return url, parts.netloc, {"sni_hostname": name}


class WebPush:
    def __init__(
        self,
        config: RelayConfig,
        transport_factory: Callable[[], httpx.AsyncBaseTransport | None],
    ) -> None:
        assert config.vapid_public_key and config.vapid_private_key_file and config.vapid_subject
        scalar = Path(config.vapid_private_key_file).read_text().strip()
        self._key = ec.derive_private_key(int.from_bytes(_unb64(scalar), "big"), ec.SECP256R1())
        self._public = config.vapid_public_key
        self._subject = config.vapid_subject
        self._transport_factory = transport_factory
        self._proxy = _environment_proxy()

    def token(self, endpoint: str, now: float) -> str:
        parts = urlsplit(endpoint)
        header = _b64(json.dumps({"typ": "JWT", "alg": "ES256"}).encode())
        claims = _b64(
            json.dumps(
                {
                    "aud": f"{parts.scheme}://{parts.netloc}",
                    "exp": int(now) + 12 * 3600,
                    "sub": self._subject,
                }
            ).encode()
        )
        r, s = decode_dss_signature(
            self._key.sign(f"{header}.{claims}".encode(), ec.ECDSA(hashes.SHA256()))
        )
        return f"{header}.{claims}.{_b64(r.to_bytes(32, 'big') + s.to_bytes(32, 'big'))}"

    def headers(self, request: dict[str, Any], now: float) -> dict[str, str]:
        topic = _b64(hashlib.sha256(request["collapse_key"].encode()).digest())[:32]
        return {
            "Content-Encoding": "aes128gcm",
            "Content-Type": "application/octet-stream",
            "TTL": str(int(request["ttl_seconds"])),
            "Urgency": "high" if request["priority"] == "high" else "normal",
            "Topic": topic,
            "Authorization": f"vapid t={self.token(request['endpoint'], now)}, k={self._public}",
        }

    async def send(self, request: dict[str, Any]) -> Result:
        url = request["endpoint"]
        transport = self._transport_factory()
        extensions: dict[str, str] = {}
        proxy = None
        try:
            record = _unb64(request["record"])
            parts = check_endpoint(url)
            headers = self.headers(request, time.time())
            if transport is None:
                proxy = None if _bypasses_proxy(parts) else self._proxy
                if proxy is None:
                    url, headers["Host"], extensions = await pinned(url)
                else:
                    await checked_by_name(url)
        except ValueError as exc:
            return invalid(str(exc))
        except OSError:  # The name did not resolve. That can be temporary.
            return unavailable()
        try:
            # The proxy is chosen above, and the certificates can still come from the environment.
            async with httpx.AsyncClient(
                transport=transport,
                proxy=proxy,
                verify=httpx.create_ssl_context(),
                trust_env=False,
                timeout=30,
            ) as client:
                # The answer is in the status. The caller chose the server, so its body stays unread.
                async with client.stream(
                    "POST", url, headers=headers, content=record, extensions=extensions
                ) as response:
                    pass
        except (httpx.InvalidURL, ValueError) as exc:  # Such as an invalid international name.
            return invalid(str(exc))
        except httpx.TransportError:
            return unavailable()
        status = response.status_code
        if status in (201, 202):
            return ACCEPTED
        if status in (404, 410):
            return GONE
        if status == 429 or status >= 500:
            return unavailable(response)
        return invalid("the push service refused the request", status)
