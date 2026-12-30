"""A test identity provider: signing keys and their JWKS on a loopback port."""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt.algorithms import RSAAlgorithm


class IdentityProvider:
    """Signs RS256 tokens and publishes the public keys at ``jwks_uri``."""

    def __init__(self) -> None:
        self.url = ""
        self.available = True
        self.fetches = 0
        self._keys: dict[str, rsa.RSAPrivateKey] = {}
        self.rotate("key-1")

    @property
    def jwks_uri(self) -> str:
        return f"{self.url}/jwks"

    def rotate(self, key_id: str) -> None:
        """Replace the signing key."""

        self._keys = {key_id: rsa.generate_private_key(public_exponent=65537, key_size=2048)}

    def jwks(self) -> dict[str, Any]:
        return {
            "keys": [
                {
                    **RSAAlgorithm.to_jwk(key.public_key(), as_dict=True),
                    "kid": key_id,
                    "use": "sig",
                    "alg": "RS256",
                }
                for key_id, key in self._keys.items()
            ]
        }

    def token(self, audience: Any, *, subject: str = "ada", **claims: Any) -> str:
        """A signed token. A claim with the value ``None`` is left out."""

        now = int(time.time())
        key_id, key = next(iter(self._keys.items()))
        payload = {
            "iss": self.url,
            "aud": audience,
            "sub": subject,
            "iat": now,
            "exp": now + 300,
            **claims,
        }
        token: str = jwt.encode(
            {name: value for name, value in payload.items() if value is not None},
            key,
            algorithm="RS256",
            headers={"kid": key_id},
        )
        return token


@contextmanager
def identity_provider() -> Iterator[IdentityProvider]:
    """Serve one identity provider until the block ends."""

    provider = IdentityProvider()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            provider.fetches += 1
            body = json.dumps(provider.jwks()).encode()
            self.send_response(200 if provider.available else 503)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args: Any) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    provider.url = f"http://127.0.0.1:{server.server_port}"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield provider
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
