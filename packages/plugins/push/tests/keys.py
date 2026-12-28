"""Receiver keys of a light member, as the apps generate them."""

from __future__ import annotations

import os

from cryptography.hazmat.primitives.asymmetric import ec
from stackemic.plugins.push import crypto


class ReceiverKeys:
    def __init__(self) -> None:
        self.private = ec.generate_private_key(ec.SECP256R1())
        self.p256dh = crypto.b64url(crypto._public_point(self.private.public_key()))
        self.auth = crypto.b64url(os.urandom(16))

    def registration(self, platform: str = "webpush", endpoint: str | None = None, **extra) -> dict:
        endpoint = endpoint or (
            "https://push.example.test/send/abc" if platform == "webpush" else "device-token-1"
        )
        return {
            "platform": platform,
            "endpoint": endpoint,
            "p256dh": self.p256dh,
            "auth": self.auth,
            **extra,
        }

    def decrypt(self, record: str) -> bytes:
        return crypto.decrypt_record(crypto.unb64url(record), self.private, self.auth)
