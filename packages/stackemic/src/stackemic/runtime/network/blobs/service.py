from __future__ import annotations

import asyncio
import base64
import weakref
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, TypeGuard

from stackemic.core.identity.tenancy import normalize_tenant
from stackemic.mesh import (
    BlobIntegrityError,
    BlobNotFoundError,
    BlobRef,
    BlobTooLargeError,
    PeerUnauthorizedError,
    PeerUnavailableError,
    ProtocolError,
)
from stackemic.mesh.blobs import valid_sha256
from stackemic.mesh.identity import valid_node_id

from ..rpc import OperationRegistry, PeerSession
from .download import (
    READ_ENVELOPE_BYTES,
    Failures,
    PieceFetch,
    choose_piece_list,
    chunk_bytes,
)
from .store import BlobStore

if TYPE_CHECKING:
    from stackemic.mesh.config import Network

    from ..peers import PeerManager
    from ..runtime import NetworkRuntime


def _is_count(value: object) -> TypeGuard[int]:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _check_sha256(sha256: str) -> None:
    if not valid_sha256(sha256):
        raise ValueError("blob sha256 must be 64 lowercase hexadecimal characters")


class BlobService:
    """Blob operations of one node: locks, local puts, peer reads, and the ``blob.read`` handler."""

    def __init__(self, runtime: NetworkRuntime, store: BlobStore) -> None:
        self._runtime = runtime
        self.store = store
        self._locks: weakref.WeakValueDictionary[str, asyncio.Lock] = weakref.WeakValueDictionary()

    @property
    def config(self) -> Network:
        return self._runtime.config

    @property
    def peers(self) -> PeerManager:
        return self._runtime.peers

    def start(self) -> None:
        self.store.open()

    def register(self, registry: OperationRegistry) -> None:
        registry.register("blob.read", self._on_read)
        registry.register("blob.pieces", self._on_pieces)

    def _lock(self, sha256: str) -> asyncio.Lock:
        lock = self._locks.get(sha256)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[sha256] = lock
        return lock

    # -- local operations ---------------------------------------------------------------------

    async def put(self, source: object, *, scope: str | None) -> BlobRef:
        temp, ref, pieces = await asyncio.to_thread(self.store.write_temp, source)
        lock = self._lock(ref.sha256)
        async with lock:
            await asyncio.to_thread(self.store.install, temp, ref, pieces)
            await asyncio.to_thread(self.store.record, ref, scope)
        return ref

    def has(self, sha256: str, *, scope: str | None) -> bool:
        _check_sha256(sha256)
        return self.store.visible(sha256, scope) is not None

    def path(self, sha256: str, *, scope: str | None) -> Path:
        _check_sha256(sha256)
        if self.store.visible(sha256, scope) is None:
            raise BlobNotFoundError("blob not found")
        return self.store.object_path(sha256)

    async def delete(self, sha256: str, *, scope: str | None) -> bool:
        _check_sha256(sha256)
        lock = self._lock(sha256)
        async with lock:
            removed, left = await asyncio.to_thread(self.store.forget, sha256, scope)
            if removed and not left:
                await asyncio.to_thread(self.store.remove_object, sha256)
        return removed

    async def pin(self, sha256: str, *, scope: str | None, pinned: bool) -> None:
        _check_sha256(sha256)
        async with self._lock(sha256):
            found = await asyncio.to_thread(self.store.set_pinned, sha256, scope, pinned)
        if not found:
            raise BlobNotFoundError("blob not found")

    async def collect_garbage(self, max_bytes: int) -> int:
        """Delete collectable blobs until usage is at most ``max_bytes``; return freed bytes."""

        usage = await asyncio.to_thread(self.store.usage)
        freed = 0
        if usage <= max_bytes:
            return 0
        for sha256, size in await asyncio.to_thread(self.store.collectable):
            if usage - freed <= max_bytes:
                break
            async with self._lock(sha256):
                if await asyncio.to_thread(self.store.forget_all, sha256):
                    await asyncio.to_thread(self.store.remove_object, sha256)
                    freed += size
        return freed

    # -- serving ------------------------------------------------------------------------------

    def _granted(
        self, session: PeerSession, body: dict[str, Any], operation: str
    ) -> tuple[str, int, str | None]:
        """The checks that ``blob.read`` and ``blob.pieces`` share.

        Returns the digest, the size, and the tenant that the reader is granted.
        """

        sha256 = body.get("sha256")
        if not isinstance(sha256, str) or not valid_sha256(sha256):
            raise ProtocolError(f"{operation} needs a sha256")
        tenant = body.get("tenant")
        if tenant is not None:
            try:
                valid = isinstance(tenant, str) and normalize_tenant(tenant) == tenant
            except ValueError:
                valid = False
            if not valid:
                raise ProtocolError(
                    f"{operation} needs a tenant that is a trusted tenant name or null"
                )
        own = session.certificate.tenant if session.certificate is not None else None
        if own is not None and tenant not in (None, own):
            raise PeerUnauthorizedError("this node is bound to another tenant")
        scope = own if own is not None else tenant
        granted = self.store.grant(sha256, scope)
        if granted is None:
            raise BlobNotFoundError("blob not found")
        return sha256, granted[0], granted[1]

    async def _on_read(self, session: PeerSession, body: dict[str, Any]) -> dict[str, Any]:
        offset = body.get("offset")
        length = body.get("length")
        sha256, size, granted_tenant = await asyncio.to_thread(
            self._granted, session, body, "blob.read"
        )
        if not _is_count(offset) or not _is_count(length):
            raise ProtocolError("blob.read needs a non-negative offset and length")
        if offset > size:
            raise ProtocolError("blob.read offset is past the end of the blob")
        count = min(length, size - offset, chunk_bytes(self._runtime.config.max_message_bytes))
        data = b""
        if count > 0:
            data = await asyncio.to_thread(self.store.read_range, sha256, offset, count)
        return {
            "size": size,
            "tenant": granted_tenant,
            "data": base64.b64encode(data).decode("ascii"),
        }

    async def _on_pieces(self, session: PeerSession, body: dict[str, Any]) -> dict[str, Any]:
        sha256, size, granted = await asyncio.to_thread(self._granted, session, body, "blob.pieces")
        pieces = await asyncio.to_thread(self.store.piece_list, BlobRef(sha256, size))
        return {"size": size, "tenant": granted, "pieces": base64.b64encode(pieces).decode("ascii")}

    # -- fetching -----------------------------------------------------------------------------

    def holders(self, sha256: str, *, scope: str | None) -> tuple[str, ...]:
        _check_sha256(sha256)
        return self.store.holders(sha256, scope)

    async def _candidates(
        self, sha256: str, scope: str | None, nodes: Sequence[str] | None
    ) -> list[str]:
        if nodes is None:
            stored = await asyncio.to_thread(self.store.holders, sha256, scope)
            views = {view.node_id: view for view in self._runtime.peers.nodes()}
            live = {"connected", "alive"}
            holders = [
                node_id for node_id in stored if node_id in views and views[node_id].state in live
            ]
            holders.sort(
                key=lambda node_id: (
                    views[node_id].path != "direct",
                    views[node_id].rtt_ms if views[node_id].rtt_ms is not None else float("inf"),
                    node_id,
                )
            )
            others = sorted(
                session.node_id
                for session in self._runtime.peers.view_sessions()
                if session.node_id not in holders
            )
            return holders + others
        chosen: list[str] = []
        for node_id in nodes:
            if not valid_node_id(node_id) or node_id == self._runtime.node_id:
                raise ValueError("nodes must hold node IDs of other nodes")
            if node_id not in chosen:
                chosen.append(node_id)
        return chosen

    async def fetch(self, ref: BlobRef, *, scope: str | None, nodes: Sequence[str] | None) -> Path:
        if not isinstance(ref, BlobRef):
            raise TypeError("fetch needs a BlobRef")
        config = self._runtime.config
        if ref.size > config.max_blob_bytes:
            raise BlobTooLargeError(f"blob exceeds max_blob_bytes ({config.max_blob_bytes})")
        certificate = self._runtime.certificate
        own = certificate.tenant if certificate is not None else None
        if own is not None and scope not in (None, own):
            raise PeerUnauthorizedError("this node is bound to another tenant")
        expected_tenant = own if own is not None else scope
        candidates = await self._candidates(ref.sha256, scope, nodes)
        lock = self._lock(ref.sha256)
        async with lock:
            size = await asyncio.to_thread(self.store.visible, ref.sha256, scope)
            if size is not None:
                if size != ref.size:
                    raise BlobIntegrityError("the local blob has another size than the reference")
                return self.store.object_path(ref.sha256)
            self._runtime.require_member("fetching a blob that this node does not hold")
            if not candidates:
                raise PeerUnavailableError("no connected peer")
            if self.store.has_object(ref.sha256):
                chosen = await choose_piece_list(
                    self, ref, scope, expected_tenant, candidates, Failures()
                )
                await asyncio.to_thread(self.store.record, ref, chosen.granted)
                return self.store.object_path(ref.sha256)
            excluded: set[str] = set()
            for _ in range(2):
                remaining = [node_id for node_id in candidates if node_id not in excluded]
                if not remaining:
                    break
                failures = Failures()
                chosen = await choose_piece_list(
                    self, ref, scope, expected_tenant, remaining, failures
                )
                await PieceFetch(
                    self, ref, scope, expected_tenant, remaining, chosen, failures
                ).run()
                if await asyncio.to_thread(self.store.partial_matches, ref):
                    path = await asyncio.to_thread(
                        self.store.install,
                        self.store.partial_path(ref.sha256),
                        ref,
                        chosen.pieces,
                    )
                    await asyncio.to_thread(self.store.record, ref, chosen.granted)
                    return path
                await asyncio.to_thread(self.store.remove_partial, ref.sha256)
                excluded |= chosen.sources | chosen.bad
            raise BlobIntegrityError("the fetched bytes do not match the blob reference")


__all__ = ["READ_ENVELOPE_BYTES", "BlobService", "chunk_bytes"]
