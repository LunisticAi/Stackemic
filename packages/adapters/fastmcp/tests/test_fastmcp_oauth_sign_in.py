"""A stock MCP client signs in with OAuth and calls a tool as the mapped user."""

from __future__ import annotations

import base64
import hashlib
import json
import socket
import threading
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, parse_qsl, urlencode, urlsplit

import httpx2
import pytest
import uvicorn
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport
from fastmcp.server.auth.providers.jwt import RSAKeyPair
from joserfc.jwk import RSAKey
from mcp.client.auth import OAuthClientProvider
from mcp.shared.auth import AuthorizationCodeResult, OAuthClientMetadata
from sqlalchemy import Boolean, Integer, String, select
from sqlalchemy.orm import Mapped, mapped_column
from stackemic import GET, POST, BaseModel, Session, Stack, Stackemic
from stackemic.adapters.fastmcp import FastMCPAdapter, OAuthIssuer
from stackemic.plugins.auth import Auth, AuthConfig, VerifiedIdentity
from stackemic.plugins.auth.providers import JWTConfig
from stackemic.tooling.testing.helpers import testing_database_for

from ._issuer import Issuer

REDIRECT = "http://127.0.0.1:9/callback"


class Person(BaseModel):
    __tablename__ = "mcp_sign_in_people"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    subject: Mapped[str] = mapped_column(String, unique=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    token_version: Mapped[int] = mapped_column(Integer, default=0)


class Profile(Stack(Person)):
    @GET("who", auth=True)
    def who(self) -> dict[str, str]:
        return {"subject": self.current_user.subject}

    @POST("seed", auth=False)
    def seed(self, subject: str) -> dict[str, str]:
        Session.add(Person(subject=subject))
        Session.commit()
        return {"subject": subject}


def _person(identity: VerifiedIdentity) -> Person | None:
    statement = select(Person).where(Person.subject == identity.subject)
    return Session.execute(statement).scalar_one_or_none()


@contextmanager
def _authorization_server():
    """A test-only authorization server: registration, PKCE codes and RS256 tokens."""

    key = RSAKeyPair.generate()
    jwk = RSAKey.import_key(key.public_key).as_dict()
    codes: dict[str, dict[str, str]] = {}

    class Handler(BaseHTTPRequestHandler):
        def _send(self, status: int, body: Any = None, **headers: str) -> None:
            payload = b"" if body is None else json.dumps(body).encode()
            self.send_response(status)
            for name, value in headers.items():
                self.send_header(name, value)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def do_GET(self) -> None:
            url = urlsplit(self.path)
            if url.path == "/jwks":
                self._send(200, {"keys": [{**jwk, "kid": "test", "use": "sig", "alg": "RS256"}]})
            elif url.path == "/.well-known/oauth-authorization-server":
                self._send(
                    200,
                    {
                        "issuer": issuer.url,
                        "authorization_endpoint": f"{issuer.url}/authorize",
                        "token_endpoint": f"{issuer.url}/token",
                        "registration_endpoint": f"{issuer.url}/register",
                        "response_types_supported": ["code"],
                        "code_challenge_methods_supported": ["S256"],
                    },
                )
            elif url.path == "/authorize":
                query = dict(parse_qsl(url.query))
                code = f"code-{len(codes)}"
                codes[code] = query
                location = urlencode({"code": code, "state": query["state"]})
                self._send(302, location=f"{query['redirect_uri']}?{location}")
            else:
                self._send(404)

        def do_POST(self) -> None:
            body = self.rfile.read(int(self.headers["content-length"])).decode()
            if self.path == "/register":
                self._send(201, {**json.loads(body), "client_id": "registered-client"})
                return
            form = {name: values[0] for name, values in parse_qs(body).items()}
            request = codes.pop(form.get("code", ""), None)
            digest = hashlib.sha256(form.get("code_verifier", "").encode()).digest()
            challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode()
            if request is None or request["code_challenge"] != challenge:
                self._send(400, {"error": "invalid_grant"})
                return
            token = issuer.token(
                form["resource"], subject="user-1", client_id=request["client_id"]
            )
            self._send(200, {"access_token": token, "token_type": "Bearer"})

        def log_message(self, *args: Any) -> None:
            return None

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    issuer = Issuer(f"http://127.0.0.1:{server.server_port}", key)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield issuer
    finally:
        server.shutdown()
        server.server_close()


@contextmanager
def _serving(app: Any, listener: socket.socket):
    server = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 10
        while not server.started:
            assert thread.is_alive() and time.monotonic() < deadline, "the server did not start"
            time.sleep(0.01)
        yield
    finally:
        server.should_exit = True
        thread.join(timeout=10)


class _Storage:
    """Keeps what one sign-in receives, as a client does."""

    def __init__(self) -> None:
        self.tokens: Any = None
        self.client: Any = None

    async def get_tokens(self) -> Any:
        return self.tokens

    async def set_tokens(self, tokens: Any) -> None:
        self.tokens = tokens

    async def get_client_info(self) -> Any:
        return self.client

    async def set_client_info(self, client: Any) -> None:
        self.client = client


@pytest.mark.integration
@pytest.mark.asyncio
async def test_a_stock_client_signs_in_and_runs_a_tool_as_the_mapped_user() -> None:
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    origin = f"http://127.0.0.1:{listener.getsockname()[1]}"
    url = f"{origin}/mcp/profile"

    with _authorization_server() as issuer:
        api = Stackemic(
            "mcp-sign-in",
            stacks=[Profile],
            database=testing_database_for([Profile]),
            plugins=[
                Auth(
                    AuthConfig(
                        jwt=JWTConfig(secret_key="local-only-secret-local-only-secret-1234"),
                        user_model=Person,
                        external_user=_person,
                    )
                )
            ],
            adapters=["starlette", FastMCPAdapter()],
            public_origin=origin,
        )
        api.fastmcp.server(
            "profile",
            endpoints={"Profile.who": {}},
            access="required",
            auth=OAuthIssuer(issuer=issuer.url, jwks_uri=issuer.jwks_uri),
        )
        storage = _Storage()
        redirects: list[str] = []

        async def redirect(authorization_url: str) -> None:
            async with httpx2.AsyncClient() as browser:
                response = await browser.get(authorization_url)
            redirects.append(response.headers["location"])

        async def callback() -> AuthorizationCodeResult:
            query = dict(parse_qsl(urlsplit(redirects[-1]).query))
            return AuthorizationCodeResult(code=query["code"], state=query["state"])

        sign_in = OAuthClientProvider(
            url,
            OAuthClientMetadata(redirect_uris=[REDIRECT], client_name="test"),
            storage,
            redirect_handler=redirect,
            callback_handler=callback,
        )
        with _serving(api.app, listener):
            async with httpx2.AsyncClient(base_url=origin) as http:
                await http.post("/mcp_sign_in_people/seed", json={"subject": "user-1"})
            async with Client(StreamableHttpTransport(url, auth=sign_in)) as client:
                result = await client.call_tool("profile_who", {})

    assert result.data == {"subject": "user-1"}
    assert storage.client.client_id == "registered-client"
    assert storage.tokens is not None
