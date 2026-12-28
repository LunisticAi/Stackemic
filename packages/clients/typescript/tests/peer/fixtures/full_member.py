"""A Python admin and a second Python full member over Iroh, for the TypeScript interoperability tests.

Commands arrive on stdin as JSON lines. Answers leave on stdout as JSON lines. Logs go to stderr.

    {"op": "invite", "roles": ["device"], "labels": ["name.phone"], "ttl_seconds": 60}
        ->  {"ticket": "..."}
    {"op": "light_sessions", "node": "admin" | "b"}  ->  {"sessions": [{node_id, labels, path,
        connected_at, last_seen_at}]}: the live light sessions of one full member
    {"op": "light_members"}  ->  {"members": [{node_id, labels, revoked}]}: the admin list
    {"op": "address", "node": "admin" | "b"}  ->  {"node_id": "...", "address": {...}}
    {"op": "routes"}  ->  {"call", "bytes", "hold", "socket", "pump", "tunnel", "push_register"}:
        the route IDs ("push_register" is null without --push)
    {"op": "push_send", "node": "admin" | "b", "targets": ["..."]}  ->  {"enqueued": [...],
        "skipped": [{node_id, reason}]}: one notification through the push application (--push)
    {"op": "is_revoked", "node": "admin" | "b", "node_id": "..."}  ->  {"revoked": true}: whether
        that member holds the revocation
    {"op": "push_requests"}  ->  {"count": 0}: the requests that the recording relay got (--push)
    {"op": "push_registration", "node": "admin" | "b", "node_id": "..."}  ->  {"present": true}
        (--push)
    {"op": "revoke", "node_id": "..."}  ->  {"revoked_at": 0.0}
    {"op": "grant", "node_id": "...", "roles": ["phone"]}  ->  {"issued_before": 0.0}: change the roles
    {"op": "revoke_b"}  ->  {"revoked_at": 0.0, "node_id": "..."}
    {"op": "stop"}  ->  {"stopped": true}

The "pump" route reads {"bytes": N} and sends N zero bytes. The "tunnel" route copies bytes
between the stream and one TCP connection to --tunnel-target. --light-stream-budget sets the
stream budget of one light member (default 4).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import tempfile
import uuid
from contextlib import AsyncExitStack
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
from sqlalchemy import text
from stackemic import (
    GET,
    POST,
    STREAM,
    BaseModel,
    JobsConfig,
    SchemaManagementConfig,
    Stack,
    Stackemic,
)
from stackemic.access import Access
from stackemic.adapters.iroh import Iroh
from stackemic.databases import SQLite
from stackemic.mesh import Network
from stackemic.plugins.push import Push, PushAdmin, http, push_application
from stackemic.runtime.boot.app.lifespan import build_lifespan_context
from stackemic.runtime.boot.schema_startup import initialize_managed_schema_if_needed
from stackemic.runtime.network import membership
from stackemic.websocket import WEBSOCKET, WebSocketConnection

PERMISSION = "peer.use"
RELAY = "https://relay.test"
CHUNK = 64 * 1024
# The TCP target of the "tunnel" route: --tunnel-target.
TUNNEL_TARGET: tuple[str, int] | None = None
OPERATOR = SimpleNamespace(
    id="operator", granted=("push.admin",), is_superuser=False, is_active=True
)
# The requests that the recording push relay got.
RELAY_REQUESTS: list[httpx.Request] = []


class Sender(Stack(BaseModel)):
    """Root endpoint that sends one notification through the merged push application."""

    @POST("notify")
    def notify(self, targets: Any, payload: Any, collapse_key: str, idempotency_key: str) -> Any:
        return Push.send(
            self,
            targets,
            payload,
            collapse_key=collapse_key,
            idempotency_key=idempotency_key,
            ttl_seconds=60,
            priority="normal",
        )


class Echo(Stack(BaseModel)):
    __tablename__ = "peer_fixture_echo"

    @POST("call", permissions=[PERMISSION])
    async def call(self, value: str = ""):
        return {"value": value}

    @STREAM
    @GET("bytes", permissions=[PERMISSION])
    async def bytes(self):
        for number in range(3):
            yield f'data: {{"n": {number}}}\n\n'

    @STREAM
    @GET("hold", permissions=[PERMISSION])
    async def hold(self):
        yield 'data: {"n": 0}\n\n'
        await asyncio.sleep(60)

    @WEBSOCKET("/ws/echo", auth={"permissions": [PERMISSION]})
    async def socket(self, websocket: WebSocketConnection):
        await websocket.accept()
        while True:
            message = await websocket.receive()
            if message["type"] == "websocket.disconnect":
                return
            if message.get("text") is not None:
                await websocket.send_text("echo:" + message["text"])

    @WEBSOCKET("/ws/pump", auth={"permissions": [PERMISSION]})
    async def pump(self, websocket: WebSocketConnection):
        await websocket.accept()
        remaining = int((await websocket.receive_json())["bytes"])
        while remaining > 0:
            size = min(remaining, CHUNK)
            await websocket.send_bytes(bytes(size))
            remaining -= size
        await websocket.close(code=1000)

    @WEBSOCKET("/ws/tunnel", auth={"permissions": [PERMISSION]})
    async def tunnel(self, websocket: WebSocketConnection):
        await websocket.accept()
        if TUNNEL_TARGET is None:
            await websocket.close(code=1011)
            return
        try:
            reader, writer = await asyncio.open_connection(*TUNNEL_TARGET)
        except OSError:
            await websocket.close(code=1011)
            return

        async def downstream() -> None:
            while data := await reader.read(CHUNK):
                await websocket.send_bytes(data)
            await websocket.close(code=1000)

        # Only the handler task may call receive(): it opens and closes the scope of each message.
        # The second task only sends.
        sender = asyncio.create_task(downstream())
        try:
            while True:
                message = await websocket.receive()
                if message["type"] == "websocket.disconnect":
                    break
                if message.get("bytes"):
                    writer.write(message["bytes"])
                    await writer.drain()
        finally:
            if sender.done():
                sender.result()
            sender.cancel()
            writer.close()


def make_app(
    root: Path, name: str, relay: str | None, push: bool, light_stream_budget: int
) -> Stackemic:
    transport = (
        Iroh(relays=(relay,), allow_insecure_relays=True)
        if relay
        else Iroh(bind_address="127.0.0.1:0")
    )
    network = Network(
        transport=transport,
        roles=("admin", "push.admin") if push else ("admin",),
        data_permissions=("admin",),
        light_stream_budget=light_stream_budget,
        expose=(Echo.call, Echo.bytes, Echo.hold, Echo.socket, Echo.pump, Echo.tunnel),
        renew_before_seconds=1.0,
        certificate_ttl_seconds=3600.0,
        role_certificate_ttl_seconds={"device": 4.0, "phone": 420.0},
        heartbeat_interval_seconds=0.5,
    )
    device = (PERMISSION, "push.register") if push else (PERMISSION,)
    extra: dict[str, Any] = {}
    if push:
        extra = {
            "apps": [
                push_application(
                    SQLite(str(root / f"{name}-push.db")),
                    mode="dev",
                    project_root=root,
                    schema_management=SchemaManagementConfig(mode="bootstrap"),
                )
            ],
            "apps_modes": {"push": "merge"},
            "jobs": JobsConfig(),
            "policy_defaults": {"auth": {"enabled": False, "required": False}},
        }
    return Stackemic(
        "peer-fixture",
        stacks=[Echo, Sender] if push else [Echo],
        database=SQLite(str(root / f"{name}.db")),
        network=network,
        mode="dev",
        schema_management=SchemaManagementConfig(mode="bootstrap"),
        project_root=root / name,
        # "device" certificates live 4 s, so the renewal tests run fast. "phone" certificates live
        # 420 s, so a renewal is due after a background wait. "browser" keeps the default.
        access=Access(
            permissions=(PERMISSION, "push.register", "push.admin") if push else (PERMISSION,),
            roles={"device": device, "browser": device, "phone": device},
        ),
        **extra,
    )


def record_relay(request: httpx.Request) -> httpx.Response:
    RELAY_REQUESTS.append(request)
    return httpx.Response(202)


def registration_present(app: Stackemic, node_id: str) -> bool:
    with app.database_runtime.engine.connect() as connection:
        return bool(
            connection.execute(
                text("select count(*) from stackemic_push_registrations where id = :id"),
                {"id": node_id},
            ).scalar()
        )


def answer(value: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(value) + "\n")
    sys.stdout.flush()


async def read_commands() -> Any:
    loop = asyncio.get_running_loop()
    while True:
        line = await loop.run_in_executor(None, sys.stdin.readline)
        if not line:
            return
        if line.strip():
            yield json.loads(line)


async def main(relay: str | None, push: bool, light_stream_budget: int) -> None:
    with tempfile.TemporaryDirectory(
        prefix="stackemic-peer-fixture-", dir="/dev/shm" if Path("/dev/shm").is_dir() else None
    ) as directory:
        root = Path(directory)
        if push:
            http.TRANSPORT_FACTORY = lambda: httpx.MockTransport(record_relay)
        admin = make_app(root, "admin", relay, push, light_stream_budget)
        member = make_app(root, "b", relay, push, light_stream_budget)
        for app in (admin, member):
            initialize_managed_schema_if_needed(app)
        membership.init_network(admin)
        stack = AsyncExitStack()
        try:
            await stack.enter_async_context(build_lifespan_context(admin)(admin.app))
            ticket = membership.create_invite(admin, roles=("admin",), ttl_seconds=60)
            await membership.join(member, ticket)
            await stack.enter_async_context(build_lifespan_context(member)(member.app))
            answer({"ready": True})
            apps = {"admin": admin, "b": member}
            if push:
                await admin.apps.push.astack(PushAdmin, principal=OPERATOR).configure_relay(
                    url=RELAY, credential="relay-credential", webpush=False
                )
            async for command in read_commands():
                operation = command.get("op")
                if operation == "invite":
                    invite = membership.create_invite(
                        admin,
                        roles=tuple(command["roles"]),
                        ttl_seconds=command.get("ttl_seconds") or 60,
                        labels=tuple(command.get("labels", ())),
                    )
                    answer({"ticket": invite.encode()})
                elif operation == "light_sessions":
                    views = apps[command["node"]].network.api.light_sessions()
                    answer(
                        {
                            "sessions": [
                                {
                                    "node_id": view.node_id,
                                    "labels": list(view.labels),
                                    "path": view.path,
                                    "connected_at": view.connected_at,
                                    "last_seen_at": view.last_seen_at,
                                }
                                for view in views
                            ]
                        }
                    )
                elif operation == "light_members":
                    answer(
                        {
                            "members": [
                                {
                                    "node_id": view.node_id,
                                    "labels": list(view.labels),
                                    "revoked": view.revoked,
                                }
                                for view in admin.network.api.light_members()
                            ]
                        }
                    )
                elif operation == "push_send":
                    receipt = (
                        await apps[command["node"]]
                        .astack(Sender)
                        .notify(
                            targets=command["targets"],
                            payload={"t": "New message"},
                            collapse_key="c1",
                            idempotency_key=uuid.uuid4().hex,
                        )
                    )
                    answer(
                        {
                            "enqueued": list(receipt.enqueued),
                            "skipped": [
                                {"node_id": item.node_id, "reason": item.reason}
                                for item in receipt.skipped
                            ],
                        }
                    )
                elif operation == "is_revoked":
                    revoked, _ = apps[command["node"]].network.revocations()
                    answer({"revoked": command["node_id"] in revoked})
                elif operation == "push_requests":
                    answer({"count": len(RELAY_REQUESTS)})
                elif operation == "push_registration":
                    answer(
                        {"present": registration_present(apps[command["node"]], command["node_id"])}
                    )
                elif operation == "address":
                    app = apps[command["node"]]
                    address = app.network.peers.local_address()
                    answer({"node_id": app.network.node_id, "address": address.to_dict()})
                elif operation == "routes":
                    routes = admin.network
                    answer(
                        {
                            "call": routes.route_for(Echo.call).id,
                            "bytes": routes.route_for(Echo.bytes).id,
                            "hold": routes.route_for(Echo.hold).id,
                            "socket": routes.route_for(Echo.socket).id,
                            "pump": routes.route_for(Echo.pump).id,
                            "tunnel": routes.route_for(Echo.tunnel).id,
                            "push_register": routes.route_for(Push.register).id if push else None,
                        }
                    )
                elif operation == "revoke":
                    receipt = membership.revoke(admin, command["node_id"], force=True)
                    answer({"revoked_at": receipt["revoked_at"]})
                elif operation == "grant":
                    receipt = await asyncio.to_thread(
                        membership.grant_roles, admin, command["node_id"], command["roles"]
                    )
                    await admin.network.revocations_changed()
                    answer({"issued_before": receipt["issued_before"]})
                elif operation == "revoke_b":
                    receipt = membership.revoke(admin, member.network.node_id, force=True)
                    answer({"revoked_at": receipt["revoked_at"], "node_id": member.network.node_id})
                elif operation == "stop":
                    answer({"stopped": True})
                    break
                else:
                    answer({"error": f"unknown operation {operation!r}"})
        finally:
            await stack.aclose()
            for app in (admin, member):
                app.database_runtime.engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--relay", default=None)
    parser.add_argument("--push", action="store_true")
    parser.add_argument("--light-stream-budget", type=int, default=4)
    parser.add_argument("--tunnel-target", default=None, metavar="HOST:PORT")
    arguments = parser.parse_args()
    if arguments.tunnel_target:
        host, port = arguments.tunnel_target.rsplit(":", 1)
        TUNNEL_TARGET = (host, int(port))
    asyncio.run(main(arguments.relay, arguments.push, arguments.light_stream_budget))
