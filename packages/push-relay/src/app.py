"""The relay: one endpoint, POST /v1/push, and a health probe. It stores nothing."""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import re
from typing import Any, Callable

import httpx
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from .apns import Apns
from .config import RelayConfig
from .fcm import Fcm
from .results import Result, invalid
from .webpush import WebPush

logger = logging.getLogger("stackemic.push_relay")

KEYS = (
    "platform",
    "endpoint",
    "record",
    "kind",
    "collapse_key",
    "ttl_seconds",
    "priority",
    "topic",
)
RECORD_MAX = 5464
ENDPOINT_MAX = 4096
TTL_MAX = 2_419_200
_COLLAPSE = re.compile(r"[A-Za-z0-9._-]{1,64}")
_BASE64URL = re.compile(r"[A-Za-z0-9_-]+")


def check_request(body: Any) -> str | None:
    """The first problem of a request body against the contract, or None."""

    if not isinstance(body, dict):
        return "the body must be a JSON object"
    for key in body:
        if key not in KEYS:
            return f"{key} is not a field of the contract"
    for key in KEYS:
        if key not in body:
            return f"{key} is required"
    if body["platform"] not in ("apns", "fcm", "webpush"):
        return "platform must be apns, fcm or webpush"
    endpoint = body["endpoint"]
    if not isinstance(endpoint, str) or not 1 <= len(endpoint) <= ENDPOINT_MAX:
        return "endpoint must have 1 to 4096 characters"
    if not endpoint.isascii():  # A browser and a device platform give only ASCII text.
        return "endpoint must be ASCII text"
    record = body["record"]
    if not isinstance(record, str) or not record or _BASE64URL.fullmatch(record) is None:
        return "record must be base64url text"
    if body["kind"] not in ("notify", "clear"):
        return "kind must be notify or clear"
    if (
        not isinstance(body["collapse_key"], str)
        or _COLLAPSE.fullmatch(body["collapse_key"]) is None
    ):
        return "collapse_key must match [A-Za-z0-9._-]{1,64}"
    ttl = body["ttl_seconds"]
    if not isinstance(ttl, int) or isinstance(ttl, bool) or not 0 <= ttl <= TTL_MAX:
        return "ttl_seconds must be an integer from 0 to 2419200"
    if body["priority"] not in ("normal", "high"):
        return "priority must be normal or high"
    if body["topic"] is not None and not isinstance(body["topic"], str):
        return "topic must be a string or null"
    return None


def create_app(
    config: RelayConfig,
    *,
    transport_factory: Callable[[], httpx.AsyncBaseTransport | None] = lambda: None,
    fcm_token: Any = None,
) -> Starlette:
    # The httpx request log holds the device token (APNs puts it in the URL).
    for name in ("httpx", "httpcore", "httpx2"):
        logging.getLogger(name).setLevel(logging.WARNING)
    senders: dict[str, Any] = {}
    if config.apns_enabled:
        senders["apns"] = Apns(config, transport_factory)
    if config.fcm_enabled:
        senders["fcm"] = Fcm(config, transport_factory, fcm_token)
    if config.webpush_enabled:
        senders["webpush"] = WebPush(config, transport_factory)

    def authorized(request: Request) -> bool:
        header = request.headers.get("authorization", "")
        scheme, _, value = header.partition(" ")
        if scheme.lower() != "bearer" or not value:
            return False
        known = False
        for credential in config.credentials:
            if hmac.compare_digest(credential.encode(), value.strip().encode()):
                known = True
        return known

    def reply(result: Result) -> Response:
        headers = {} if result.retry_after is None else {"Retry-After": str(result.retry_after)}
        if result.reason is None:
            return Response(status_code=result.status, headers=headers)
        return JSONResponse(result.body(), status_code=result.status, headers=headers)

    async def push(request: Request) -> Response:
        if not authorized(request):
            return JSONResponse(
                {"reason": "invalid", "detail": "unknown credential"}, status_code=401
            )
        raw = await request.body()
        try:
            body = json.loads(raw)
        except ValueError:
            return reply(invalid("the body is not JSON"))
        if isinstance(body, dict) and isinstance(body.get("record"), str):
            if len(body["record"]) > RECORD_MAX:
                return reply(Result(413, reason="invalid", detail="record is too long"))
        problem = check_request(body)
        if problem is not None:
            return reply(invalid(problem))
        sender = senders.get(body["platform"])
        if sender is None:
            return reply(invalid(f"{body['platform']} is not configured on this relay"))
        result = await sender.send(body)
        logger.info(
            "push platform=%s status=%s upstream=%s endpoint=%s",
            body["platform"],
            result.status,
            result.upstream,
            hashlib.sha256(body["endpoint"].encode()).hexdigest()[:12],
        )
        return reply(result)

    async def health(request: Request) -> Response:
        return JSONResponse({"ok": True})

    return Starlette(
        routes=[Route("/v1/push", push, methods=["POST"]), Route("/v1/health", health)]
    )
