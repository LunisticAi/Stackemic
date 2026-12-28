"""A test identity provider: an RSA key and its JWKS on a loopback port."""

from __future__ import annotations

import json
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from fastmcp.server.auth.providers.jwt import RSAKeyPair
from joserfc.jwk import RSAKey


class Issuer:
    def __init__(self, url: str, key: RSAKeyPair) -> None:
        self.url = url
        self.jwks_uri = f"{url}/jwks"
        self._key = key

    def token(self, audience: str, *, subject: str = "user-1", **claims: Any) -> str:
        options: dict[str, Any] = {"issuer": self.url, "audience": audience, "subject": subject}
        for name in ("issuer", "expires_in_seconds", "scopes"):
            if name in claims:
                options[name] = claims.pop(name)
        client_id = claims.pop("client_id", "client-1")
        return self._key.create_token(
            additional_claims={"client_id": client_id, **claims}, kid="test", **options
        )


@contextmanager
def serving_issuer():
    key = RSAKeyPair.generate()
    jwk = RSAKey.import_key(key.public_key).as_dict()
    body = json.dumps({"keys": [{**jwk, "kid": "test", "use": "sig", "alg": "RS256"}]}).encode()

    class Jwks(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            self.send_response(200)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args: Any) -> None:
            return None

    server = ThreadingHTTPServer(("127.0.0.1", 0), Jwks)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield Issuer(f"http://127.0.0.1:{server.server_port}", key)
    finally:
        server.shutdown()
        server.server_close()
