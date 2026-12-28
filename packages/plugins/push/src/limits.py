"""Size and field limits of the push platforms."""

from __future__ import annotations

import re

from .crypto import b64url
from .errors import PushPayloadTooLarge

#: Web Push: header (86 bytes) + plaintext + delimiter + tag must fit one 4096 byte record.
WEBPUSH_BODY_MAX = 4096
#: APNs: the base64url record. 256 bytes of the 4096 byte payload stay for ``aps`` and the relay keys.
APNS_RECORD_B64_MAX = 3840
#: FCM: the base64url record in a data field.
FCM_RECORD_B64_MAX = 4000
COLLAPSE_KEY = re.compile(r"[A-Za-z0-9._-]{1,64}")
TTL_MAX = 2_419_200


def limit_for(platform: str) -> int:
    """The size limit of ``platform`` (bytes for webpush, base64url characters otherwise)."""

    limits = {"webpush": WEBPUSH_BODY_MAX, "apns": APNS_RECORD_B64_MAX, "fcm": FCM_RECORD_B64_MAX}
    return limits[platform]


def check_size(platform: str, record: bytes) -> None:
    """Raise ``PushPayloadTooLarge`` when ``record`` does not fit ``platform``."""

    if platform == "webpush":
        size, limit = len(record), WEBPUSH_BODY_MAX
    elif platform == "apns":
        size, limit = len(b64url(record)), APNS_RECORD_B64_MAX
    elif platform == "fcm":
        size, limit = len(b64url(record)), FCM_RECORD_B64_MAX
    else:
        raise ValueError(f"unknown platform: {platform}")
    if size > limit:
        raise PushPayloadTooLarge(platform, size, limit)
