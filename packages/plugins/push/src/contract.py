"""The relay contract: the JSON schema, and a checker for the request body."""

from __future__ import annotations

import json
import re
from importlib import resources
from typing import Any, Mapping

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
PLATFORMS = ("apns", "fcm", "webpush")
KINDS = ("notify", "clear")
PRIORITIES = ("normal", "high")
RECORD_MAX = 5464
ENDPOINT_MAX = 4096
TTL_MAX = 2_419_200
_COLLAPSE = re.compile(r"[A-Za-z0-9._-]{1,64}")
_BASE64URL = re.compile(r"[A-Za-z0-9_-]+")


def load_schema() -> dict[str, Any]:
    """The JSON schema (2020-12) of the relay contract."""

    text = (resources.files("stackemic.plugins.push") / "contract/relay-v1.schema.json").read_text()
    schema: dict[str, Any] = json.loads(text)
    return schema


def validate_request(body: Mapping[str, Any]) -> None:
    """Check a PushRequest body. Raises ValueError that names the field."""

    if not isinstance(body, Mapping):
        raise ValueError("body: must be an object")
    for key in body:
        if key not in KEYS:
            raise ValueError(f"{key}: is not a field of the contract")
    for key in KEYS:
        if key not in body:
            raise ValueError(f"{key}: is required")
    if body["platform"] not in PLATFORMS:
        raise ValueError("platform: must be apns, fcm or webpush")
    endpoint = body["endpoint"]
    if not isinstance(endpoint, str) or not 1 <= len(endpoint) <= ENDPOINT_MAX:
        raise ValueError(f"endpoint: must be a string of 1 to {ENDPOINT_MAX} characters")
    record = body["record"]
    if (
        not isinstance(record, str)
        or not 1 <= len(record) <= RECORD_MAX
        or _BASE64URL.fullmatch(record) is None
    ):
        raise ValueError(f"record: must be base64url text of 1 to {RECORD_MAX} characters")
    if body["kind"] not in KINDS:
        raise ValueError("kind: must be notify or clear")
    collapse = body["collapse_key"]
    if not isinstance(collapse, str) or _COLLAPSE.fullmatch(collapse) is None:
        raise ValueError("collapse_key: must match [A-Za-z0-9._-]{1,64}")
    ttl = body["ttl_seconds"]
    if not isinstance(ttl, int) or isinstance(ttl, bool) or not 0 <= ttl <= TTL_MAX:
        raise ValueError(f"ttl_seconds: must be an integer from 0 to {TTL_MAX}")
    if body["priority"] not in PRIORITIES:
        raise ValueError("priority: must be normal or high")
    topic = body["topic"]
    if topic is not None and not isinstance(topic, str):
        raise ValueError("topic: must be a string or null")
