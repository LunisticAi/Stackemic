"""One Stackemic node for the network end-to-end tests, configured only by environment variables.

Every node of the Docker and distant tests runs this module under ``uvicorn node_app:app``. The
``stackemic network`` commands load ``node_app:api``. The test driver reaches the ``Control``
endpoints over plain HTTP on the node itself (``ctl.py``); peers reach ``whoami`` and
``admin_ping`` through ``network.call``.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import os
import stat
import tempfile
import time
from contextlib import nullcontext
from dataclasses import asdict, replace
from pathlib import Path
from typing import Any, Literal, Optional

from sqlalchemy import func, select
from sqlalchemy.orm.exc import ObjectDeletedError, StaleDataError
from stackemic import (
    POST,
    STREAM,
    BaseModel,
    JobsConfig,
    Network,
    SchemaManagementConfig,
    Service,
    Stack,
    Stackemic,
    Vectors,
    job,
)
from stackemic.access import Access
from stackemic.adapters.iroh import Iroh
from stackemic.adapters.lancedb import LanceDB
from stackemic.core.identity.tenancy import tenant_scope
from stackemic.databases import SQLite
from stackemic.embeddings import DeterministicEmbedder
from stackemic.mesh import BlobRef, NetworkError, NotOwnerError, OwnerUnknownError
from stackemic.mesh.schema import CHANGES_TABLE
from stackemic.runtime.network.replication.sync import table_digest
from stackemic.runtime.services.schema_management.target import migration_target
from stackemic.tooling.testing import write_initial_revision
from stackemic.vectors import Embed, Key, Vector, VectorModel
from stackemic.websocket import WEBSOCKET, WebSocketConnection

_ENV = os.environ


def _list(name: str, default: str = "") -> tuple[str, ...]:
    return tuple(item.strip() for item in _ENV.get(name, default).split(",") if item.strip())


NAME = _ENV.get("STACKEMIC_E2E_NAME", "node")
NODE_ROLES = _list("STACKEMIC_E2E_ROLES", "client")
QUEUES = _list("STACKEMIC_E2E_QUEUES")
ROUTE = _ENV.get("STACKEMIC_E2E_ROUTE", "e2e")
RELAYS = _list("STACKEMIC_E2E_RELAYS")
INSECURE_RELAYS = _ENV.get("STACKEMIC_E2E_INSECURE_RELAYS") == "1"
DATA = Path(_ENV.get("STACKEMIC_E2E_DATA", "/data"))
BIND = _ENV.get("STACKEMIC_E2E_BIND", "0.0.0.0:0")
RETENTION = float(_ENV.get("STACKEMIC_E2E_RETENTION", "2"))
CERTIFICATE_TTL = float(_ENV.get("STACKEMIC_E2E_CERTIFICATE_TTL", str(30 * 24 * 3600)))
RENEW_BEFORE = float(_ENV.get("STACKEMIC_E2E_RENEW_BEFORE", str(7 * 24 * 3600)))
REPLICATED = ("e2e_notes", "e2e_profiles")
ECHO_PORT = int(_ENV.get("STACKEMIC_E2E_ECHO_PORT", "7071"))
BLOB_STORE_MAX_BYTES = (
    int(_ENV["STACKEMIC_E2E_BLOB_STORE_MAX_BYTES"])
    if _ENV.get("STACKEMIC_E2E_BLOB_STORE_MAX_BYTES")
    else None
)
BLOB_GC_INTERVAL = float(_ENV.get("STACKEMIC_E2E_BLOB_GC_INTERVAL", "600"))
ADMIT = _ENV.get("STACKEMIC_E2E_ADMIT", "")
LABELS = _list("STACKEMIC_E2E_LABELS")
APP_VERSION = _ENV.get("STACKEMIC_E2E_APP_VERSION", "")
PROTOCOLS = tuple(int(item) for item in _list("STACKEMIC_E2E_PROTOCOLS"))
VIEW_SIZE = int(_ENV.get("STACKEMIC_E2E_VIEW_SIZE", "3"))

KEY_DIR = DATA / "keys"
PROJECT_ROOT = DATA / "project"
KEY_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
PROJECT_ROOT.mkdir(parents=True, exist_ok=True)


class E2ENote(BaseModel):
    """A ``multi_writer`` row with a tenant column."""

    __tablename__ = "e2e_notes"
    __tenant_key__ = "tenant_id"

    tenant_id: Optional[str] = None
    title: str = ""
    body: str = ""
    counter: int = 0


class E2EProfile(BaseModel):
    """An ``owner`` row: only the node that created it may change it."""

    __tablename__ = "e2e_profiles"

    name: str = ""
    bio: str = ""


class E2ERun(BaseModel):
    """A local record of each job execution on this node (not replicated)."""

    __tablename__ = "e2e_runs"

    tag: str = ""
    node: str = ""
    attempt: int = 0
    job_id: str = ""


def _session() -> Any:
    # Plain ORM sessions: capture records every write, and tenant scoping of the managed
    # ``Session`` does not hide rows of other tenants from the test driver.
    return api.database_runtime.session_local()


def _edit(note: str, values: dict[str, Any]) -> bool:
    """Set the non-null ``values`` on one note; ``False`` when the note is gone."""

    with _session() as session:
        row = session.get(E2ENote, note)
        if row is None:
            return False
        for name, value in values.items():
            if value is not None:
                setattr(row, name, value)
        try:
            session.commit()
        except (StaleDataError, ObjectDeletedError):
            return False
        return True


def _note(row: E2ENote) -> dict[str, Any]:
    body = row.body or ""
    if len(body) > 256:
        # Large rows are compared by digest, so a note list stays small.
        body = f"sha256:{hashlib.sha256(body.encode()).hexdigest()}:{len(body)}"
    return {
        "id": row.id,
        "tenant_id": row.tenant_id,
        "title": row.title,
        "body": body,
        "counter": row.counter,
    }


class E2EDoc(VectorModel):
    """A replicated vector: written on one node, found by a semantic search on every node."""

    __tablename__ = "e2e_docs"
    __network__ = "multi_writer"

    key: Key[str]
    text: Embed[Literal["semantic"]]
    vector: Vector[8] | None = None


class ProbeAdmission:
    """Admission that records every offer and its release.

    ``admit`` answers every offer with ``True``. In ``refuse`` mode it answers ``False`` for
    the offers that carry ``requirements["admission"] == "decide"``, so only the admission
    scenario depends on it and the other job scenarios still run on this node.
    """

    def __init__(self, answer: str) -> None:
        self.answer = answer
        self.records: list[dict[str, Any]] = []

    def admit(self, offer: Any) -> bool:
        decided = offer.requirements.get("admission") == "decide"
        admitted = not (self.answer == "refuse" and decided)
        self.records.append(
            {
                "dispatch_id": offer.dispatch_id,
                "operation": offer.operation,
                "decided": decided,
                "answer": "admit" if admitted else "refuse",
                "outcome": None,
            }
        )
        return admitted

    def release(self, offer: Any, outcome: str) -> None:
        self.records.append(
            {
                "dispatch_id": offer.dispatch_id,
                "operation": offer.operation,
                "decided": offer.requirements.get("admission") == "decide",
                "answer": None,
                "outcome": outcome,
            }
        )


ADMISSION = ProbeAdmission(ADMIT) if ADMIT in ("refuse", "admit") else None


def _edit_profile(profile: str, bio: str) -> dict[str, Any]:
    with _session() as session:
        row = session.get(E2EProfile, profile)
        if row is None:
            return {"error": "missing"}
        row.bio = bio
        try:
            session.commit()
        except NotOwnerError as error:
            session.rollback()
            return {"error": error.code}
        return {"ok": True}


def _blob_bytes(seed: str, size: int) -> bytes:
    block = hashlib.sha256(seed.encode()).digest()
    return (block * (size // len(block) + 1))[:size]


# The TCP echo server of this process (started once by ``Control.start_echo``).
_ECHO: dict[str, Any] = {}


async def _echo(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    """Send every byte back; a half-close of the client ends the connection."""

    try:
        while True:
            data = await reader.read(65536)
            if not data:
                break
            writer.write(data)
            await writer.drain()
    except OSError:
        pass
    finally:
        writer.close()


def _tree_entries(root: Path) -> list[dict[str, Any]]:
    """Files (content as hex, mode) and empty directories of ``root``, by relative path."""

    entries: list[dict[str, Any]] = []
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root).as_posix()
        if path.is_dir():
            if not any(path.iterdir()):
                entries.append({"path": relative, "directory": True})
        else:
            mode = stat.S_IMODE(path.stat().st_mode)
            entries.append(
                {"path": relative, "hex": path.read_bytes().hex(), "mode": f"{mode:04o}"}
            )
    return entries


# What this node serves of each blob: the ``blob.read`` and ``blob.pieces`` answers by digest. With
# ``corrupt`` set, every ``blob.read`` answer has its first byte flipped, so a test sees how much
# a bad peer costs a fetch.
_BLOB_PROBE: dict[str, Any] = {"reads": {}, "pieces": {}, "corrupt": False}


def _install_blob_probe(blobs: Any) -> None:
    """Wrap the blob handlers of ``blobs`` before the network starts and registers them."""

    on_read, on_pieces = blobs._on_read, blobs._on_pieces

    async def read(session: Any, body: dict[str, Any]) -> dict[str, Any]:
        answer = await on_read(session, body)
        reads = _BLOB_PROBE["reads"]
        reads[body["sha256"]] = reads.get(body["sha256"], 0) + 1
        if _BLOB_PROBE["corrupt"] and answer["data"]:
            data = bytearray(base64.b64decode(answer["data"]))
            data[0] ^= 1
            answer = {**answer, "data": base64.b64encode(bytes(data)).decode("ascii")}
        return answer

    async def pieces(session: Any, body: dict[str, Any]) -> dict[str, Any]:
        answer = await on_pieces(session, body)
        served = _BLOB_PROBE["pieces"]
        served[body["sha256"]] = served.get(body["sha256"], 0) + 1
        return answer

    blobs._on_read = read
    blobs._on_pieces = pieces


def _remote_status(status: Any) -> dict[str, Any]:
    if status is None:
        return {"state": None}
    return {
        "state": status.state,
        "node_id": status.node_id,
        "origin_node": status.origin_node,
        "result": None if status.result is None else dict(status.result),
    }


class Probe(Stack(BaseModel)):
    """A streaming route and a WebSocket route that other nodes open with ``open_stream``."""

    __tablename__ = "e2e_probe"

    @STREAM
    @POST("ticks", permissions=["client", "runner"])
    async def ticks(self):
        for number in range(3):
            yield f'data: {{"n": {number}}}\n\n'

    @STREAM
    @POST("runner-ticks", permissions=["runner"])
    async def runner_ticks(self):
        """The streaming route that only nodes with the runner permission may open."""

        yield 'data: {"n": 0}\n\n'

    @WEBSOCKET("/echo", auth={"permissions": ["client", "runner"]})
    async def echo(self, websocket: WebSocketConnection):
        await websocket.accept()
        while True:
            message = await websocket.receive()
            if message["type"] == "websocket.disconnect":
                return
            if message.get("text") is not None:
                await websocket.send_text(message["text"])


class Control(Stack(BaseModel)):
    __tablename__ = "e2e"

    @POST
    def status(self) -> dict[str, Any]:
        return {
            "name": NAME,
            "node_id": self.network.node_id,
            "nodes": [asdict(view) for view in self.network.nodes()],
        }

    @POST
    async def add_doc(self, key: str, text: str) -> dict[str, Any]:
        await Vectors.add(E2EDoc(key=key, text=text))
        return {"key": key}

    @POST
    async def search_docs(self, text: str) -> dict[str, Any]:
        rows = await Vectors.resource(E2EDoc).query(query=text).limit(5).rows()
        return {"keys": [row["key"] for row in rows]}

    @POST
    async def put_blob(self, seed: str, size: int, tenant: Optional[str] = None) -> dict[str, Any]:
        with tenant_scope(tenant) if tenant is not None else nullcontext():
            ref = await self.network.blobs.put(_blob_bytes(seed, size))
        return {"sha256": ref.sha256, "size": ref.size}

    @POST
    async def fetch_blob(
        self,
        sha256: str,
        size: int,
        tenant: Optional[str] = None,
        nodes: Optional[list[str]] = None,
        pin: bool = False,
    ) -> dict[str, Any]:
        """Fetch a blob; ``pin`` pins it at once, before garbage collection can take it."""

        try:
            with tenant_scope(tenant) if tenant is not None else nullcontext():
                path = await self.network.blobs.fetch(BlobRef(sha256, size), nodes=nodes)
                if pin:
                    await self.network.blobs.pin(sha256)
        except NetworkError as error:
            return {"error": error.code}
        try:
            data = path.read_bytes()
        except OSError as error:
            return {"error": type(error).__name__}
        return {"sha256": hashlib.sha256(data).hexdigest(), "size": len(data)}

    @POST
    async def pin_blob(self, sha256: str) -> dict[str, Any]:
        await self.network.blobs.pin(sha256)
        return {"ok": True}

    @POST
    async def unpin_blob(self, sha256: str) -> dict[str, Any]:
        await self.network.blobs.unpin(sha256)
        return {"ok": True}

    @POST
    def blob_holders(self, sha256: str) -> dict[str, Any]:
        """The other nodes that hold the blob, as this node's holder index lists them."""

        return {"holders": sorted(self.network.blobs.holders(sha256))}

    @POST
    def has_blob(self, sha256: str) -> dict[str, Any]:
        return {"has": bool(self.network.blobs.has(sha256))}

    @POST
    async def delete_blob(self, sha256: str) -> dict[str, Any]:
        return {"deleted": await self.network.blobs.delete(sha256)}

    @POST
    def blob_probe(
        self, sha256: str, reset: bool = False, corrupt: Optional[bool] = None
    ) -> dict[str, Any]:
        """What this node served of ``sha256``; ``reset`` clears it, ``corrupt`` sets the mode."""

        if reset:
            _BLOB_PROBE["reads"].pop(sha256, None)
            _BLOB_PROBE["pieces"].pop(sha256, None)
        if corrupt is not None:
            _BLOB_PROBE["corrupt"] = corrupt
        return {
            "reads": _BLOB_PROBE["reads"].get(sha256, 0),
            "pieces": _BLOB_PROBE["pieces"].get(sha256, 0),
            "corrupt": _BLOB_PROBE["corrupt"],
        }

    @POST
    async def start_echo(self) -> dict[str, Any]:
        """Start (once per process) the TCP echo server that the ``echo`` service forwards to."""

        if "server" not in _ECHO:
            _ECHO["server"] = await asyncio.start_server(_echo, "127.0.0.1", ECHO_PORT)
        return {"port": ECHO_PORT}

    @POST
    async def stream_ticks(self, node_id: str, route: str = "ticks") -> dict[str, Any]:
        """Open the streaming route ``Probe.ticks`` (or ``Probe.runner_ticks``) of a node and
        collect its events."""

        try:
            channel = await self.network.open_stream(node_id, STREAMS[route])
            events = [event.data async for event in channel.events()]
        except NetworkError as error:
            return {"error": error.code}
        return {"events": events, "close_code": channel.close_code}

    @POST
    async def echo_over_websocket(self, node_id: str, text: str) -> dict[str, Any]:
        """Send ``text`` to the WebSocket route ``Probe.echo`` of a node and return the answer."""

        try:
            async with self.network.open_stream(node_id, Probe.echo) as channel:
                await channel.send_text(text)
                message = await asyncio.wait_for(channel.receive(), 10)
        except NetworkError as error:
            return {"error": error.code}
        return {"text": message.data}

    @POST
    async def echo_over_forward(self, node_id: str, text: str) -> dict[str, Any]:
        """Send ``text`` through a forward to the ``echo`` service of a node and read it back."""

        raw = text.encode()
        try:
            async with self.network.forward(node_id, "echo", allow_local_users=True) as forward:
                reader, writer = await asyncio.open_connection("127.0.0.1", forward.port)
                try:
                    writer.write(raw)
                    await writer.drain()
                    data = await asyncio.wait_for(reader.readexactly(len(raw)), 10)
                finally:
                    writer.close()
        except NetworkError as error:
            return {"error": error.code}
        except (OSError, asyncio.IncompleteReadError, asyncio.TimeoutError) as error:
            return {"error": type(error).__name__}
        return {"text": data.decode()}

    @POST
    async def echo_over_unix_forward(self, node_id: str, text: str) -> dict[str, Any]:
        """Send ``text`` through a Unix-socket forward and report the mode of the socket file."""

        raw = text.encode()
        path = Path(tempfile.mkdtemp(prefix="fw-", dir=DATA)) / "echo.sock"
        try:
            async with self.network.forward(node_id, "echo", unix_path=path) as forward:
                mode = oct(stat.S_IMODE(path.stat().st_mode))
                reader, writer = await asyncio.open_unix_connection(str(path))
                try:
                    writer.write(raw)
                    await writer.drain()
                    data = await asyncio.wait_for(reader.readexactly(len(raw)), 10)
                finally:
                    writer.close()
                assert forward.address == str(path)
        except NetworkError as error:
            return {"error": error.code}
        except (OSError, asyncio.IncompleteReadError, asyncio.TimeoutError) as error:
            return {"error": type(error).__name__}
        return {"mode": mode, "text": data.decode()}

    @POST
    async def put_tree_probe(self) -> dict[str, Any]:
        """Put a small directory tree and return the ref of its manifest."""

        root = Path(tempfile.mkdtemp(prefix="tree-", dir=DATA)) / "source"
        (root / "sub").mkdir(parents=True)
        (root / "bin").mkdir()
        (root / "empty").mkdir()
        (root / "a.txt").write_bytes(b"alpha")
        (root / "sub" / "b.txt").write_bytes(b"beta")
        script = root / "bin" / "run.sh"
        script.write_bytes(b"#!/bin/sh\n")
        script.chmod(0o755)
        ref = await self.network.blobs.put_tree(root)
        return {"sha256": ref.sha256, "size": ref.size}

    @POST
    async def fetch_tree_probe(
        self, sha256: str, size: int, nodes: Optional[list[str]] = None
    ) -> dict[str, Any]:
        """Fetch a tree into a new directory and describe what was written."""

        destination = Path(tempfile.mkdtemp(prefix="tree-", dir=DATA)) / "fetched"
        try:
            path = await self.network.blobs.fetch_tree(
                BlobRef(sha256, size), destination, nodes=nodes
            )
        except NetworkError as error:
            return {"error": error.code}
        return {"entries": _tree_entries(path)}

    @POST
    def write_note(
        self,
        title: str,
        body: str = "",
        counter: int = 0,
        tenant: Optional[str] = None,
        note: Optional[str] = None,
    ) -> dict[str, Any]:
        with _session() as session:
            values: dict[str, Any] = {
                "title": title,
                "body": body,
                "counter": counter,
                "tenant_id": tenant,
            }
            if note is not None:
                values["id"] = note
            row = E2ENote(**values)
            session.add(row)
            session.commit()
            return {"id": row.id}

    @POST
    def edit_note(
        self,
        note: str,
        title: Optional[str] = None,
        body: Optional[str] = None,
        counter: Optional[int] = None,
    ) -> dict[str, Any]:
        return {"ok": _edit(note, {"title": title, "body": body, "counter": counter})}

    @POST
    def write_notes(
        self, prefix: str, count: int, tenant: Optional[str] = None, body_size: int = 0
    ) -> dict[str, Any]:
        """Write ``count`` notes with the IDs ``<prefix>-<n>`` in one transaction.

        ``body_size`` fills each body with that many characters, to test large rows.
        """

        with _session() as session:
            ids = [f"{prefix}-{index:04d}" for index in range(count)]
            body = "x" * body_size
            session.add_all(
                E2ENote(id=note, title=note, body=body, counter=0, tenant_id=tenant) for note in ids
            )
            session.commit()
            return {"ids": ids}

    @POST
    def edit_notes(
        self,
        notes: list[str],
        title: Optional[str] = None,
        body: Optional[str] = None,
        counter: Optional[int] = None,
    ) -> dict[str, Any]:
        """Set the given columns of every note in ``notes`` that this node holds."""

        values = {"title": title, "body": body, "counter": counter}
        return {"edited": sum(1 for note in notes if _edit(note, values))}

    @POST
    def delete_note(self, note: str) -> dict[str, Any]:
        with _session() as session:
            row = session.get(E2ENote, note)
            if row is None:
                return {"ok": False}
            session.delete(row)
            try:
                session.commit()
            except (StaleDataError, ObjectDeletedError):
                return {"ok": False}
            return {"ok": True}

    @POST
    def notes(self) -> list[dict[str, Any]]:
        with _session() as session:
            rows = session.execute(select(E2ENote).order_by(E2ENote.id)).scalars()
            return [_note(row) for row in rows]

    @POST
    def digest(self) -> dict[str, str]:
        with api.database_runtime.engine.connect() as connection:
            return {name: table_digest(connection, name) for name in REPLICATED}

    @POST
    def log(self) -> dict[str, Any]:
        """The number of changes in the local change log (compaction shrinks it)."""

        with api.database_runtime.engine.connect() as connection:
            count = connection.execute(select(func.count()).select_from(CHANGES_TABLE)).scalar()
        return {"changes": int(count or 0)}

    @POST
    def write_profile(self, name: str) -> dict[str, Any]:
        with _session() as session:
            row = E2EProfile(name=name, bio="")
            session.add(row)
            session.commit()
            return {"id": row.id}

    @POST
    def profiles(self) -> list[dict[str, Any]]:
        with _session() as session:
            rows = session.execute(select(E2EProfile).order_by(E2EProfile.id)).scalars()
            return [{"id": row.id, "name": row.name, "bio": row.bio} for row in rows]

    @POST
    def edit_profile(self, profile: str, bio: str) -> dict[str, Any]:
        return _edit_profile(profile, bio)

    @POST(permissions=["client", "runner"])
    def edit_profile_of_peer(self, profile: str, bio: str) -> dict[str, Any]:
        """The edit that a peer may run: ``edit_profile_at_owner`` routes it to the owner."""

        return _edit_profile(profile, bio)

    @POST
    def owner_of(self, profile: str) -> dict[str, Any]:
        try:
            return {"owner": self.network.owner_of(E2EProfile, profile)}
        except OwnerUnknownError as error:
            return {"error": error.code}

    @POST
    async def edit_profile_at_owner(self, profile: str, bio: str) -> dict[str, Any]:
        try:
            return {
                "answer": await self.network.call_owner(
                    E2EProfile,
                    profile,
                    Control.edit_profile_of_peer,
                    {"profile": profile, "bio": bio},
                )
            }
        except NetworkError as error:
            return {"error": error.code}

    @POST
    def submit(
        self,
        tag: str,
        sleep: float = 0.0,
        node: Optional[str] = None,
        requirements: Optional[dict[str, Any]] = None,
        placement_timeout_seconds: Optional[float] = None,
    ) -> dict[str, Any]:
        """Enqueue the job ``run``; ``node`` pins it to the queue of that one node."""

        handle = self.jobs.enqueue(
            Control.run,
            {"tag": tag, "sleep": sleep},
            idempotency_key=tag,
            queue=f"node:{node}" if node is not None else None,
            requirements=requirements,
            placement_timeout_seconds=placement_timeout_seconds,
        )
        return {"job_id": handle.id, "origin_node": handle.origin_node}

    @POST
    def cancel_job(self, job_id: str) -> dict[str, Any]:
        status = self.jobs.cancel(job_id, reason="cancelled by the end-to-end test")
        return {"state": None if status is None else status.state}

    @POST
    def job_status(self, job_id: str) -> dict[str, Any]:
        status = self.jobs.get(job_id)
        if status is None:
            return {"state": None}
        return {
            "state": status.state,
            "node_id": status.node_id,
            "attempt": status.attempt,
            "error": status.last_error_type,
        }

    @POST
    async def job_status_remote(self, job_id: str, origin: str) -> dict[str, Any]:
        """The status of a routed job, read on its origin through ``self.network.jobs``."""

        try:
            return _remote_status(await self.network.jobs.get(job_id, origin=origin))
        except NetworkError as error:
            return {"error": error.code}

    @POST
    async def cancel_job_remote(self, job_id: str, origin: str) -> dict[str, Any]:
        try:
            status = await self.network.jobs.cancel(
                job_id, origin=origin, reason="cancelled from another node"
            )
        except NetworkError as error:
            return {"error": error.code}
        return _remote_status(status)

    @POST
    def admissions(self) -> list[dict[str, Any]]:
        return [] if ADMISSION is None else list(ADMISSION.records)

    @POST
    def runs(self) -> list[dict[str, Any]]:
        with _session() as session:
            rows = session.execute(select(E2ERun).order_by(E2ERun.created_at)).scalars()
            return [
                {"tag": row.tag, "node": row.node, "attempt": row.attempt, "job_id": row.job_id}
                for row in rows
            ]

    @POST
    async def call(
        self, node: str, operation: str, body: Optional[dict[str, Any]] = None
    ) -> dict[str, Any]:
        try:
            return {"data": await self.network.call(node, CALLABLE[operation], body or {})}
        except NetworkError as error:
            return {"error": error.code}

    @POST(permissions=["client", "runner"])
    def whoami(self) -> dict[str, Any]:
        caller = self.current_user
        return {
            "node_id": self.network.node_id,
            "caller": caller.node_id,
            "granted": list(caller.granted),
        }

    @POST(permissions=["admin"])
    def admin_ping(self) -> dict[str, Any]:
        return {"pong": self.network.node_id}

    @POST(permissions=["runner"])
    def runner_ping(self) -> dict[str, Any]:
        return {"pong": self.network.node_id}

    @job
    async def run(self, tag: str, sleep: float = 0.0) -> None:
        with _session() as session:
            session.add(
                E2ERun(
                    tag=tag,
                    node=self.network.node_id,
                    attempt=self.job.attempt,
                    job_id=self.job.id,
                )
            )
            session.commit()
        deadline = time.monotonic() + sleep
        while time.monotonic() < deadline:
            # A cancelled job stops at its next check, as an application job should.
            await self.job.raise_if_cancelled()
            await asyncio.sleep(min(0.25, max(0.0, deadline - time.monotonic())))
        async with self.job.finish("succeeded", "done", {"tag": tag}):
            pass


# The test driver names peer endpoints as strings over HTTP; the app maps them to symbols.
CALLABLE = {
    "Control.whoami": Control.whoami,
    "Control.admin_ping": Control.admin_ping,
    "Control.runner_ping": Control.runner_ping,
    "Control.status": Control.status,
}
STREAMS = {"ticks": Probe.ticks, "runner_ticks": Probe.runner_ticks}

ACCESS = Access(permissions=("client", "runner"))

api = Stackemic(
    "stackemic-e2e",
    access=ACCESS,
    stacks=[Control, Probe, Stack(E2ENote), Stack(E2EProfile), Stack(E2ERun), Stack(E2EDoc)],
    database=SQLite(str(DATA / "node.db")),
    vectors=LanceDB(uri=str(DATA / "lancedb")),
    embeddings={"semantic": DeterministicEmbedder(dimensions=8)},
    jobs=JobsConfig(
        poll_interval_seconds=0.1,
        lease_seconds=5.0,
        heartbeat_interval_seconds=0.5,
        max_concurrent_jobs=2,
    ),
    network=Network(
        transport=Iroh(
            relays=RELAYS,
            bind_address=BIND,
            allow_insecure_relays=INSECURE_RELAYS,
        ),
        roles=NODE_ROLES,  # type: ignore[arg-type]
        # Every node of these tests writes and reads replicated rows, clients included.
        data_permissions=("admin", "client", "runner"),
        view_size=VIEW_SIZE,
        queues=QUEUES,
        # A runner runs the jobs of nodes with these permissions, and an origin lets them
        # cancel its jobs. Only a runner claims jobs.
        job_permissions=("client", "admin"),
        claim_permissions=("runner",),
        labels=LABELS,
        admission=ADMISSION,
        blob_store_max_bytes=BLOB_STORE_MAX_BYTES,
        blob_gc_interval_seconds=BLOB_GC_INTERVAL,
        expose=(
            Control.whoami,
            Control.admin_ping,
            Control.runner_ping,
            Probe.ticks,
            Probe.runner_ticks,
            Probe.echo,
            Control.edit_profile_of_peer,
        ),
        services={
            "echo": Service(target=f"127.0.0.1:{ECHO_PORT}", permissions=("client", "runner"))
        },
        scopes={
            E2ENote: "multi_writer",
            E2EProfile: "owner",
            Control.run: ROUTE,
        },
        key_dir=KEY_DIR,
        heartbeat_interval_seconds=0.5,
        dead_after_seconds=5.0,
        claim_lease_seconds=5.0,
        sync_interval_seconds=0.25,
        change_retention_seconds=RETENTION,
        certificate_ttl_seconds=CERTIFICATE_TTL,
        renew_before_seconds=RENEW_BEFORE,
        rpc_timeout_seconds=10.0,
    ),
    policy_defaults={"auth": {"enabled": False}},
    mode="dev",
    schema_management=SchemaManagementConfig(mode="bootstrap"),
    project_root=PROJECT_ROOT,
)
if not migration_target(api).has_application_revisions:
    write_initial_revision(api)
# Only the end-to-end test changes these: one node acts as another version.
if APP_VERSION:
    api.network.versions = replace(api.network.versions, application=APP_VERSION)
if PROTOCOLS:
    api.network.protocols = PROTOCOLS
_install_blob_probe(api.network.blobs)
app = api.app
