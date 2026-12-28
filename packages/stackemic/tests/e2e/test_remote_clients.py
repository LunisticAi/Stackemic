"""Remote callers against a live application: a page on another origin, scripts and MCP clients."""

from __future__ import annotations

import functools
import ipaddress
import json
import os
import ssl
import subprocess
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import httpx
import pytest
import uvicorn
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport
from sqlalchemy import Boolean, ForeignKey, Integer, String, select
from sqlalchemy.orm import Mapped, mapped_column
from stackemic import GET, POST, BaseModel, Session, Stack, Stackemic
from stackemic.adapters.fastmcp import FastMCPAdapter, OAuthIssuer
from stackemic.adapters.starlette import StarletteAdapter
from stackemic.databases import SQLite
from stackemic.plugins.auth import (
    Auth,
    AuthConfig,
    BaseAPIKey,
    ExternalIssuer,
    JWTConfig,
    JWTProvider,
    VerifiedIdentity,
    generate_api_key,
)
from stackemic.tooling.testing import write_initial_revision
from stackemic.websocket import WEBSOCKET, WebSocketConnection

from tools.testing_identity_provider import IdentityProvider, identity_provider

from .test_js_client_live_calls import _free_port

ROOT = Path(__file__).resolve().parents[4]
JWT = JWTConfig(secret_key="local-only-secret-local-only-secret-1234")
AUDIENCE = "https://remote-users.example.com"
API_KEY = generate_api_key()


class RemoteUser(BaseModel):
    __tablename__ = "remote_e2e_users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(50))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)


class RemoteUserKey(BaseAPIKey):
    __tablename__ = "remote_e2e_user_keys"

    user_id: Mapped[int] = mapped_column(ForeignKey("remote_e2e_users.id"))


class RemoteUsers(Stack(RemoteUser)):
    @GET("me", auth=True)
    def me(self) -> dict[str, str]:
        return {"name": self.current_user.name}

    @POST("save", auth=True)
    def save(self, note: str) -> dict[str, str]:
        key = self.request.headers.get("idempotency-key", "")
        return {"name": self.current_user.name, "note": note, "key": key}

    @WEBSOCKET("live", auth=True, message_type=dict[str, str])
    async def live(self, websocket: WebSocketConnection) -> None:
        await websocket.accept()
        await websocket.ready()
        await websocket.send_json({"name": self.current_user.name})
        async for _ in websocket.iter_json():
            pass


def _user_of(identity: VerifiedIdentity) -> RemoteUser | None:
    return Session.execute(
        select(RemoteUser).where(RemoteUser.name == identity.subject)
    ).scalar_one_or_none()


def _application(directory: Path, api: str, frontend: str, idp: IdentityProvider) -> Stackemic:
    key = RemoteUserKey()
    key.set_key(API_KEY)
    app = Stackemic(
        "remote-clients-e2e",
        mode="dev",
        stacks=[RemoteUsers, Stack(RemoteUserKey)],
        project_root=directory,
        database=SQLite(str(directory / "remote.db")),
        schema_management={"mode": "bootstrap"},
        prefix="/api",
        adapters=[StarletteAdapter(), FastMCPAdapter()],
        public_origin=api,
        cors={"allow_origins": [frontend]},
        plugins=[
            Auth(
                AuthConfig(
                    jwt=JWT,
                    user_model=RemoteUser,
                    api_keys=RemoteUserKey,
                    external_user=_user_of,
                    external_issuers=[
                        ExternalIssuer(issuer=idp.url, audience=AUDIENCE, jwks_uri=idp.jwks_uri)
                    ],
                )
            )
        ],
        seeds={
            RemoteUser: [{"id": 1, "name": "ada", "is_active": True}],
            RemoteUserKey: [
                {
                    "name": "ci",
                    "user_id": 1,
                    "is_active": True,
                    "key_locator": key.key_locator,
                    "key_hash": key.key_hash,
                }
            ],
        },
        seed_on_startup=True,
    )
    app.fastmcp.server("tools", endpoints=["RemoteUsers.me"], access="required")
    app.fastmcp.server(
        "oauth",
        endpoints=["RemoteUsers.me"],
        access="required",
        auth=OAuthIssuer(issuer=idp.url, jwks_uri=idp.jwks_uri),
    )
    write_initial_revision(app)
    return app


def _certificate(directory: Path) -> tuple[Path, Path]:
    """A self-signed certificate for the test host names and for the loopback address."""

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "example.test")])
    now = datetime.now(timezone.utc)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(
            x509.SubjectAlternativeName(
                [
                    x509.DNSName("*.example.test"),
                    x509.IPAddress(ipaddress.ip_address("127.0.0.1")),
                ]
            ),
            critical=False,
        )
        .sign(key, hashes.SHA256())
    )
    certificate_path = directory / "certificate.pem"
    key_path = directory / "key.pem"
    certificate_path.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    return certificate_path, key_path


@contextmanager
def _pages(directory: Path, certificate: tuple[Path, Path]) -> Iterator[tuple[str, str]]:
    """Two frontend origins that serve the same page."""

    class Handler(SimpleHTTPRequestHandler):
        def log_message(self, *_args: Any) -> None:
            return

    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(*certificate)
    handler = functools.partial(Handler, directory=str(directory))
    servers = [ThreadingHTTPServer(("127.0.0.1", 0), handler) for _ in range(2)]
    for server in servers:
        server.socket = context.wrap_socket(server.socket, server_side=True)
    threads = [threading.Thread(target=item.serve_forever, daemon=True) for item in servers]
    for thread in threads:
        thread.start()
    try:
        yield (
            f"https://app.example.test:{servers[0].server_port}",
            f"https://other.example.test:{servers[1].server_port}",
        )
    finally:
        for server, thread in zip(servers, threads, strict=True):
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)


@contextmanager
def _served(app: Any, port: int, certificate: tuple[Path, Path]) -> Iterator[None]:
    """Serve one ASGI application over HTTPS, as a deployment does."""

    server = uvicorn.Server(
        uvicorn.Config(
            app,
            host="127.0.0.1",
            port=port,
            log_level="error",
            lifespan="on",
            ssl_certfile=str(certificate[0]),
            ssl_keyfile=str(certificate[1]),
        )
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 15
        while not server.started and thread.is_alive() and time.monotonic() < deadline:
            time.sleep(0.05)
        assert server.started, "the test server did not start"
        yield
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        assert not thread.is_alive(), "the test server did not stop"


@contextmanager
def _remote(tmp_path: Path, mode: str) -> Iterator[dict[str, Any]]:
    """Serve the application, or only its MCP servers, and describe it to a caller."""

    page_directory = tmp_path / "page"
    page_directory.mkdir()
    certificate = _certificate(tmp_path)
    port = _free_port()
    api = f"https://api.example.test:{port}"
    with identity_provider() as idp, _pages(page_directory, certificate) as (frontend, foreign):
        app = _application(tmp_path, api, frontend, idp)
        served = app.app if mode == "application" else app.fastmcp.public_app()
        with _served(served, port, certificate):
            yield {
                "address": f"https://127.0.0.1:{port}",
                "certificate": str(certificate[0]),
                "mode": mode,
                "projectKey": app.project_key,
                "api": api,
                "frontend": frontend,
                "foreign": foreign,
                "issuer": idp.url,
                "pageDirectory": str(page_directory),
                "apiKey": API_KEY,
                "unknownKey": generate_api_key(),
                "tokens": {
                    "own": JWTProvider(JWT).create_access_token({"sub": "1"}, token_version=0),
                    "external": idp.token(AUDIENCE),
                    "otherAudience": idp.token("https://other.example.com"),
                    "expired": idp.token(AUDIENCE, exp=int(time.time()) - 600),
                    "server": idp.token(f"{api}/mcp/oauth"),
                },
            }


@pytest.mark.e2e
@pytest.mark.parametrize("mode", ["application", "public_app"])
def test_a_page_on_another_origin_uses_each_credential(tmp_path: Path, mode: str) -> None:
    with _remote(tmp_path, mode) as remote:
        package = ROOT / "packages/clients/typescript"
        result = subprocess.run(
            ["node", str(package / "tests/e2e/remote/browser.mjs")],
            cwd=package,
            env={**os.environ, "STACKEMIC_REMOTE_E2E": json.dumps(remote)},
            text=True,
            capture_output=True,
            timeout=90,
        )
        assert result.returncode == 0, result.stdout + result.stderr
        assert f"remote page ({mode}): PASS" in result.stdout


@pytest.mark.e2e
@pytest.mark.asyncio
async def test_scripts_and_mcp_clients_use_each_credential(tmp_path: Path) -> None:
    with _remote(tmp_path, "application") as remote:
        tokens = remote["tokens"]
        accepted = (
            {"X-API-Key": API_KEY},
            {"Authorization": f"Bearer {tokens['own']}"},
            {"Authorization": f"Bearer {tokens['external']}"},
        )
        refused = (
            {},
            {"X-API-Key": remote["unknownKey"]},
            {"Authorization": f"Bearer {tokens['otherAudience']}"},
            {"Authorization": f"Bearer {tokens['expired']}"},
            {"Authorization": f"Bearer {tokens['server']}"},
        )
        # A script has no resolver for the test names: it sends the public name as ``Host``.
        trust = ssl.create_default_context(cafile=remote["certificate"])
        host = {"Host": remote["api"].removeprefix("https://")}

        def connect(**options: Any) -> httpx.AsyncClient:
            options["headers"] = {**host, **dict(options.get("headers") or {})}
            return httpx.AsyncClient(verify=trust, **options)

        async with connect(base_url=remote["address"]) as http:
            for headers in accepted:
                response = await http.get("/api/remote_e2e_users/me", headers=headers)
                assert (response.status_code, response.json()) == (200, {"name": "ada"})
                for protocol in ("legacy", "2026-07-28"):
                    transport = StreamableHttpTransport(
                        f"{remote['address']}/mcp/tools",
                        headers=headers,
                        httpx_client_factory=connect,
                    )
                    async with Client(transport, mode=protocol) as client:
                        result = await client.call_tool("remoteusers_me", {})
                        assert result.structured_content == {"name": "ada"}
            for headers in refused:
                response = await http.get("/api/remote_e2e_users/me", headers=headers)
                assert response.status_code == 403
                response = await http.post("/mcp/tools", json={}, headers=headers)
                assert response.status_code == 401
            other_host = await http.get(
                "/api/remote_e2e_users/me",
                headers={"Host": "other.example.test", "X-API-Key": API_KEY},
            )
            assert other_host.status_code == 421
