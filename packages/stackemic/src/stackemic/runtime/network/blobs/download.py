from __future__ import annotations

import asyncio
import base64
import binascii
import hashlib
from collections import Counter, deque
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from stackemic.mesh import (
    BlobIntegrityError,
    BlobNotFoundError,
    BlobRef,
    NetworkError,
    PeerCallError,
    PeerUnavailableError,
    ProtocolError,
)
from stackemic.mesh.blobs import PIECE_DIGEST_BYTES, piece_count, piece_range
from stackemic.mesh.config import MIN_MESSAGE_BYTES

from ..rpc import PeerSession, holding, larger_message_limit, request, smaller_message_limit

if TYPE_CHECKING:
    from .service import BlobService

# The part of a blob.read answer that is not data: the envelope, the request ID, the size, and
# the tenant (at most 256 code points, 12 bytes each once escaped).
READ_ENVELOPE_BYTES = 4096
PIECE_LIST_SOURCES = 3


def chunk_bytes(limit: int) -> int:
    """The most blob bytes whose base64 form fits a message of ``limit`` bytes."""

    return (limit - READ_ENVELOPE_BYTES) // 4 * 3


def _checked_tenant(
    answer: dict[str, Any], ref: BlobRef, expected_tenant: str | None, operation: str
) -> str | None:
    size = answer.get("size")
    if isinstance(size, bool) or not isinstance(size, int) or size != ref.size:
        raise ProtocolError(f"{operation} answered another size")
    granted = answer.get("tenant")
    if granted is not None and (expected_tenant is None or granted != expected_tenant):
        raise ProtocolError(f"{operation} answered another tenant")
    return granted


def _decoded(answer: dict[str, Any], field: str, operation: str) -> bytes:
    text = answer.get(field)
    if not isinstance(text, str):
        raise ProtocolError(f"{operation} answered no {field}")
    try:
        return base64.b64decode(text, validate=True)
    except (binascii.Error, ValueError) as error:
        raise ProtocolError(f"{operation} answered malformed {field}") from error


def parse_read(
    answer: dict[str, Any], ref: BlobRef, expected_tenant: str | None, length: int
) -> tuple[bytes, str | None]:
    granted = _checked_tenant(answer, ref, expected_tenant, "blob.read")
    data = _decoded(answer, "data", "blob.read")
    if len(data) > length or (length > 0 and not data):
        raise ProtocolError("blob.read answered a wrong number of bytes")
    return data, granted


def parse_pieces(
    answer: dict[str, Any], ref: BlobRef, expected_tenant: str | None
) -> tuple[bytes, str | None]:
    granted = _checked_tenant(answer, ref, expected_tenant, "blob.pieces")
    pieces = _decoded(answer, "pieces", "blob.pieces")
    if len(pieces) != piece_count(ref.size) * PIECE_DIGEST_BYTES:
        raise ProtocolError("blob.pieces answered a wrong number of pieces")
    return pieces, granted


class Failures:
    """Why peers did not deliver; the flags choose the error of a fetch that runs out of peers."""

    def __init__(self) -> None:
        self.unavailable = False
        self.not_found = False
        self.integrity = False

    def error(self) -> NetworkError:
        if self.not_found and not self.unavailable and not self.integrity:
            return BlobNotFoundError("no peer holds the blob")
        if self.integrity and not self.unavailable and not self.not_found:
            return BlobIntegrityError("every peer sent bytes that do not match the blob")
        return PeerUnavailableError("no peer delivered the blob")

    def call_failed(self, error: PeerCallError) -> None:
        if error.code == BlobNotFoundError.code:
            self.not_found = True
        else:
            self.unavailable = True


@dataclass(frozen=True)
class PieceList:
    """The piece list that a fetch trusts, the tenant it is granted, and who is who."""

    pieces: bytes
    granted: str | None
    sources: frozenset[str]
    bad: frozenset[str]


async def choose_piece_list(
    service: BlobService,
    ref: BlobRef,
    scope: str | None,
    expected_tenant: str | None,
    candidates: list[str],
    failures: Failures,
) -> PieceList:
    """Ask up to three peers for the piece list and trust the list that most of them return."""

    config = service.config
    answers: dict[str, tuple[bytes, str | None]] = {}
    invalid: set[str] = set()

    async def ask(node_id: str) -> None:
        try:
            session = await service.peers.connect(node_id)
            answer = await request(
                session.connection,
                "blob.pieces",
                {"sha256": ref.sha256, "tenant": scope},
                max_bytes=config.max_message_bytes,
                timeout=config.rpc_timeout_seconds,
            )
            answers[node_id] = parse_pieces(answer, ref, expected_tenant)
        except PeerUnavailableError:
            failures.unavailable = True
        except PeerCallError as error:
            failures.call_failed(error)
        except ProtocolError:
            invalid.add(node_id)
            failures.integrity = True

    waiting = deque(candidates)
    while waiting and len(answers) < PIECE_LIST_SOURCES:
        batch = [
            waiting.popleft() for _ in range(min(PIECE_LIST_SOURCES - len(answers), len(waiting)))
        ]
        await asyncio.gather(*(ask(node_id) for node_id in batch))
    if not answers:
        raise failures.error()
    position = {node_id: index for index, node_id in enumerate(candidates)}
    votes = Counter(pieces for pieces, _ in answers.values())
    first = {
        pieces: min(position[node_id] for node_id, (found, _) in answers.items() if found == pieces)
        for pieces in votes
    }
    chosen = min(votes, key=lambda pieces: (-votes[pieces], first[pieces]))
    sources = frozenset(node_id for node_id, (pieces, _) in answers.items() if pieces == chosen)
    disagreeing = frozenset(answers) - sources
    if disagreeing:
        failures.integrity = True
    tenants = {answers[node_id][1] for node_id in sources}
    granted = None if tenants == {None} else expected_tenant
    return PieceList(chosen, granted, sources, frozenset(invalid) | disagreeing)


class PieceFetch:
    """One attempt to fill the partial file of a blob from many peers, one verified piece at a time."""

    def __init__(
        self,
        service: BlobService,
        ref: BlobRef,
        scope: str | None,
        expected_tenant: str | None,
        candidates: list[str],
        piece_list: PieceList,
        failures: Failures,
    ) -> None:
        self._service = service
        self._ref = ref
        self._scope = scope
        self._expected_tenant = expected_tenant
        self._candidates = candidates
        self._list = piece_list
        self._failures = failures
        self._count = piece_count(ref.size)
        self._done: set[int] = set()
        self._in_flight: dict[int, set[str]] = {}
        self._finished = False

    async def run(self) -> None:
        store = self._service.store
        await asyncio.to_thread(store.open_partial, self._ref)
        self._done = await asyncio.to_thread(store.verified_pieces, self._ref, self._list.pieces)
        waiting = deque(node for node in self._candidates if node not in self._list.bad)
        tasks: set[asyncio.Task[None]] = set()
        limit = self._service.config.blob_fetch_peers
        try:
            while len(self._done) < self._count:
                while waiting and len(tasks) < limit:
                    tasks.add(asyncio.create_task(self._worker(waiting.popleft())))
                if not tasks:
                    raise self._failures.error()
                finished, tasks = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                for task in finished:
                    task.result()
        finally:
            self._finished = True
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)

    def _take(self, node_id: str) -> int | None:
        """The lowest missing piece that no worker fetches; else one that only others fetch."""

        for index in range(self._count):
            if index not in self._done and index not in self._in_flight:
                self._in_flight[index] = {node_id}
                return index
        for index in range(self._count):
            if index not in self._done and node_id not in self._in_flight[index]:
                self._in_flight[index].add(node_id)
                return index
        return None

    def _release(self, index: int, node_id: str) -> None:
        holders = self._in_flight.get(index)
        if holders is None:
            return
        holders.discard(node_id)
        if not holders:
            del self._in_flight[index]

    async def _worker(self, node_id: str) -> None:
        service = self._service
        try:
            session = await service.peers.connect(node_id)
        except PeerUnavailableError:
            self._failures.unavailable = True
            return
        with holding(session):
            await self._read_pieces(node_id, session)

    async def _read_pieces(self, node_id: str, session: PeerSession) -> None:
        service = self._service
        config = service.config
        limit = ceiling = config.max_message_bytes
        expected = self._list.pieces
        while not self._finished:
            index = self._take(node_id)
            if index is None:
                return
            offset, length = piece_range(self._ref.size, index)
            data = bytearray()
            while len(data) < length:
                wanted = min(chunk_bytes(limit), length - len(data))
                body = {
                    "sha256": self._ref.sha256,
                    "tenant": self._scope,
                    "offset": offset + len(data),
                    "length": wanted,
                }
                try:
                    answer = await request(
                        session.connection,
                        "blob.read",
                        body,
                        max_bytes=config.max_message_bytes,
                        timeout=config.rpc_timeout_seconds,
                    )
                    chunk, _ = parse_read(answer, self._ref, self._expected_tenant, wanted)
                except PeerUnavailableError:
                    if limit == MIN_MESSAGE_BYTES:
                        self._failures.unavailable = True
                        self._release(index, node_id)
                        return
                    # A read of this size did not finish in time: never ask this peer for more.
                    limit = ceiling = smaller_message_limit(limit)
                    continue
                except PeerCallError as error:
                    self._failures.call_failed(error)
                    self._release(index, node_id)
                    return
                except ProtocolError:
                    self._failures.unavailable = True
                    self._release(index, node_id)
                    return
                data += chunk
                limit = larger_message_limit(limit, ceiling)
            start = index * PIECE_DIGEST_BYTES
            if hashlib.sha256(data).digest() != expected[start : start + PIECE_DIGEST_BYTES]:
                self._failures.integrity = True
                self._release(index, node_id)
                return
            if index not in self._done:
                await asyncio.to_thread(
                    service.store.write_piece, self._ref.sha256, offset, bytes(data)
                )
                self._done.add(index)
            self._release(index, node_id)


__all__ = [
    "PIECE_LIST_SOURCES",
    "READ_ENVELOPE_BYTES",
    "Failures",
    "PieceFetch",
    "PieceList",
    "choose_piece_list",
    "chunk_bytes",
    "parse_pieces",
    "parse_read",
]
