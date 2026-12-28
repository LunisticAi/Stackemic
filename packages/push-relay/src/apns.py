"""APNs over HTTP/2 with a provider token (ES256)."""

from __future__ import annotations

import base64
import json
import time
from typing import Any, Callable

import httpx
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature

from .config import RelayConfig
from .results import ACCEPTED, GONE, Result, invalid, unavailable

TOKEN_SECONDS = 50 * 60
PRODUCTION = "https://api.push.apple.com"
SANDBOX = "https://api.sandbox.push.apple.com"
DEAD_REASONS = ("BadDeviceToken", "Unregistered")


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


class ProviderToken:
    """The ES256 token of the team key; it is made again after 50 minutes."""

    def __init__(self, key_pem: bytes, key_id: str, team_id: str) -> None:
        key = serialization.load_pem_private_key(key_pem, password=None)
        if not isinstance(key, ec.EllipticCurvePrivateKey):
            raise ValueError("the APNs key must be an EC key")
        self._key, self._key_id, self._team_id = key, key_id, team_id
        self._value: str | None = None
        self._made = 0.0

    def get(self, now: float | None = None) -> str:
        now = time.time() if now is None else now
        if self._value is None or now - self._made >= TOKEN_SECONDS:
            header = _b64(json.dumps({"alg": "ES256", "kid": self._key_id}).encode())
            claims = _b64(json.dumps({"iss": self._team_id, "iat": int(now)}).encode())
            signature = self._key.sign(f"{header}.{claims}".encode(), ec.ECDSA(hashes.SHA256()))
            r, s = decode_dss_signature(signature)
            raw = r.to_bytes(32, "big") + s.to_bytes(32, "big")
            self._value, self._made = f"{header}.{claims}.{_b64(raw)}", now
        return self._value


class Apns:
    def __init__(
        self,
        config: RelayConfig,
        transport_factory: Callable[[], httpx.AsyncBaseTransport | None],
    ) -> None:
        from pathlib import Path

        assert config.apns_key_file and config.apns_key_id and config.apns_team_id
        self._config = config
        self._token = ProviderToken(
            Path(config.apns_key_file).read_bytes(), config.apns_key_id, config.apns_team_id
        )
        self._base = PRODUCTION if config.apns_production else SANDBOX
        self._transport_factory = transport_factory

    def payload(self, request: dict[str, Any]) -> dict[str, Any]:
        if request["kind"] == "clear":
            aps: dict[str, Any] = {"content-available": 1}
        else:
            aps = {"mutable-content": 1, "alert": {"title": "New notification"}}
        return {"aps": aps, "v": 1, "c": request["record"]}

    def headers(self, request: dict[str, Any], now: float) -> dict[str, str]:
        topic = request.get("topic") or self._config.apns_topic
        headers = {
            "authorization": f"bearer {self._token.get(now)}",
            "apns-push-type": "background" if request["kind"] == "clear" else "alert",
            "apns-priority": "10"
            if request["priority"] == "high" and request["kind"] == "notify"
            else "5",
            "apns-expiration": str(int(now) + int(request["ttl_seconds"])),
            "apns-collapse-id": request["collapse_key"],
        }
        if topic:
            headers["apns-topic"] = topic
        return headers

    async def send(self, request: dict[str, Any]) -> Result:
        url = f"{self._base}/3/device/{request['endpoint']}"
        try:
            async with httpx.AsyncClient(
                transport=self._transport_factory(), http2=True, timeout=30
            ) as client:
                response = await client.post(
                    url,
                    headers=self.headers(request, time.time()),
                    content=json.dumps(self.payload(request)).encode(),
                )
        except httpx.TransportError:
            return unavailable()
        return map_status(response)


def map_status(response: httpx.Response) -> Result:
    status = response.status_code
    if status == 200:
        return ACCEPTED
    if status == 410:
        return GONE
    reason = ""
    try:
        reason = str(response.json().get("reason", ""))
    except (ValueError, AttributeError):
        pass
    if status == 400:
        if reason in DEAD_REASONS:
            return GONE
        return invalid(reason or "APNs refused the request", status)
    if status == 413:
        return Result(413, reason="invalid", detail="payload too large", upstream=status)
    if status == 429 or status >= 500:
        return unavailable(response)
    return Result(
        502, reason="invalid", detail=reason or "APNs refused the credentials", upstream=status
    )
