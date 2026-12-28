"""Transports: how a prepared message reaches the platform, and the outcome of each attempt."""

from __future__ import annotations

import hashlib
import re
import time
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
from typing import Any, Literal, Mapping

import httpx

from . import http
from .crypto import b64url, vapid_jwt

DEFAULT_RETRY_SECONDS = 30.0


@dataclass(frozen=True)
class PushMessage:
    platform: str
    endpoint: str
    record: bytes
    kind: str
    collapse_key: str
    ttl_seconds: int
    priority: str


@dataclass(frozen=True)
class PushOutcome:
    kind: Literal["delivered", "gone", "retry", "failed"]
    after_seconds: float | None = None
    reason: str | None = None
    status: int | None = None


def retry_after(response: httpx.Response) -> float | None:
    """The ``Retry-After`` of a response, in seconds, from a number or an HTTP date."""

    value = response.headers.get("retry-after")
    if value is None:
        return None
    value = value.strip()
    if re.fullmatch(r"[0-9]{1,9}", value):
        return float(value)
    try:
        moment = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    return max(0.0, moment.timestamp() - time.time())


def _retry(response: httpx.Response | None) -> PushOutcome:
    after = retry_after(response) if response is not None else None
    return PushOutcome(
        "retry",
        after_seconds=DEFAULT_RETRY_SECONDS if after is None else after,
        status=None if response is None else response.status_code,
    )


class RelayTransport:
    """Send to the push relay of the network (see the relay contract)."""

    def __init__(self, url: str, credential: str) -> None:
        self._url = url.rstrip("/") + "/v1/push"
        self._credential = credential

    def body(self, message: PushMessage) -> dict[str, Any]:
        return {
            "platform": message.platform,
            "endpoint": message.endpoint,
            "record": b64url(message.record),
            "kind": message.kind,
            "collapse_key": message.collapse_key,
            "ttl_seconds": message.ttl_seconds,
            "priority": message.priority,
            "topic": None,
        }

    async def deliver(self, message: PushMessage) -> PushOutcome:
        import json

        try:
            response = await http.post(
                self._url,
                headers={
                    "Authorization": f"Bearer {self._credential}",
                    "Content-Type": "application/json",
                },
                content=json.dumps(self.body(message)).encode(),
                guard=False,
            )
        except httpx.TransportError:
            return _retry(None)
        status = response.status_code
        if status == 202:
            return PushOutcome("delivered", status=status)
        if status == 410:
            return PushOutcome("gone", status=status)
        if status == 429 or status >= 500:
            return _retry(response)
        return PushOutcome("failed", status=status, reason="relay_refused")


class WebPushTransport:
    """Send an encrypted record straight to a Web Push service (RFC 8030, RFC 8292)."""

    def __init__(self, public: str, private: str, subject: str) -> None:
        self._public = public
        self._private = private
        self._subject = subject

    def headers(self, message: PushMessage) -> dict[str, str]:
        from urllib.parse import urlsplit

        parts = urlsplit(message.endpoint)
        token = vapid_jwt(
            self._private,
            f"{parts.scheme}://{parts.netloc}",
            self._subject,
            int(time.time()) + 12 * 3600,
        )
        topic = b64url(hashlib.sha256(message.collapse_key.encode()).digest())[:32]
        return {
            "Content-Encoding": "aes128gcm",
            "Content-Type": "application/octet-stream",
            "TTL": str(message.ttl_seconds),
            "Urgency": "high" if message.priority == "high" else "normal",
            "Topic": topic,
            "Authorization": f"vapid t={token}, k={self._public}",
        }

    async def deliver(self, message: PushMessage) -> PushOutcome:
        try:
            response = await http.post(
                message.endpoint,
                headers=self.headers(message),
                content=message.record,
                guard=True,
            )
        except httpx.InvalidURL:
            return PushOutcome("failed", reason="invalid_endpoint")
        except ValueError:
            return PushOutcome("failed", reason="private_address")
        except httpx.RequestError:
            return _retry(None)
        status = response.status_code
        if status in (201, 202):
            return PushOutcome("delivered", status=status)
        if status in (404, 410):
            return PushOutcome("gone", status=status)
        if status == 429 or status >= 500:
            return _retry(response)
        return PushOutcome("failed", status=status, reason="refused")


def transport_for(
    platform: str, settings: Mapping[str, Any]
) -> RelayTransport | WebPushTransport | None:
    """The transport of ``platform`` from the stored settings, or ``None`` when none is configured."""

    relay = settings.get("relay")
    vapid = settings.get("vapid")
    if platform == "webpush":
        if relay and relay.get("webpush"):
            return RelayTransport(relay["url"], relay["credential"])
        if vapid:
            return WebPushTransport(vapid["public"], vapid["private"], vapid["subject"])
        return None
    if platform in ("apns", "fcm") and relay:
        return RelayTransport(relay["url"], relay["credential"])
    return None
