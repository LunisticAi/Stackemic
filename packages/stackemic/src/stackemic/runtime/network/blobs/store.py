from __future__ import annotations

import hashlib
import os
import stat
import tempfile
import time
import uuid
from collections.abc import Iterable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from sqlalchemy import and_, delete, func, literal_column, or_, select, update
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from stackemic.mesh import BlobNotFoundError, BlobRef, BlobTooLargeError, NetworkConfigError
from stackemic.mesh.blobs import PIECE_DIGEST_BYTES, piece_bytes, piece_count, piece_range
from stackemic.mesh.identity import ensure_private_dir
from stackemic.mesh.schema import BLOB_HOLDERS_TABLE, BLOBS_TABLE

from ..replication.capture import delete_framework_row, write_framework_row

if TYPE_CHECKING:
    from ..runtime import NetworkRuntime

OBJECTS_DIR = "objects"
PARTIAL_DIR = "partial"
PIECES_DIR = "pieces"
TEMP_DIR = "tmp"
COPY_BLOCK_BYTES = 1_048_576
PARTIAL_MAX_AGE_SECONDS = 7 * 24 * 3600
_WINDOWS = os.name == "nt"
HOLDER_NAMESPACE = uuid.UUID("5f0c3a0e-3c1b-4f53-9a54-7b2a6c1d8e11")


def _tenant_key(tenant: str | None) -> str:
    return "" if tenant is None else tenant


def _tenant_value(key: str) -> str | None:
    return None if key == "" else key


def _sync_directory(path: Path) -> None:
    if _WINDOWS:
        return
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


class BlobStore:
    """The blob directory and the ``_stackemic_blobs`` records of one node.

    File methods and record writes (``record``, ``forget``) run in a worker thread. Record
    reads (``visible``, ``grant``) run on the event loop thread.
    """

    def __init__(self, runtime: NetworkRuntime, root: Path, max_blob_bytes: int) -> None:
        self._runtime = runtime
        self.root = Path(root)
        self._max_blob_bytes = max_blob_bytes
        self._opened = False

    # -- file methods -------------------------------------------------------------------------

    def open(self) -> None:
        """Create the private directories, drop interrupted puts, and drop stale partial files."""

        for path in (
            self.root,
            self.root / OBJECTS_DIR,
            self.root / PARTIAL_DIR,
            self.root / PIECES_DIR,
            self.root / TEMP_DIR,
        ):
            ensure_private_dir(path, error=NetworkConfigError, label="blob directory")
        for entry in (self.root / TEMP_DIR).iterdir():
            entry.unlink(missing_ok=True)
        oldest = time.time() - PARTIAL_MAX_AGE_SECONDS
        for entry in (self.root / PARTIAL_DIR).iterdir():
            if entry.is_file() and entry.stat().st_mtime < oldest:
                entry.unlink(missing_ok=True)
        self._opened = True

    def _require_open(self) -> None:
        if not self._opened:
            raise RuntimeError("the node network is not started")

    def object_path(self, sha256: str) -> Path:
        return self.root / OBJECTS_DIR / sha256[:2] / sha256

    def partial_path(self, sha256: str) -> Path:
        return self.root / PARTIAL_DIR / sha256

    def pieces_path(self, sha256: str) -> Path:
        return self.root / PIECES_DIR / sha256

    def has_object(self, sha256: str) -> bool:
        return self.object_path(sha256).is_file()

    def write_temp(self, source: object) -> tuple[Path, BlobRef, bytes]:
        """Copy ``source`` into ``tmp/`` while hashing it.

        Returns the temporary file, its ref, and its piece list.
        """

        self._require_open()
        if not isinstance(source, (bytes, bytearray, memoryview, os.PathLike)):
            raise TypeError("blob source must be bytes or a path")
        if isinstance(source, os.PathLike):
            expected = os.stat(source).st_size
        else:
            expected = memoryview(source).nbytes
        self._check_size(expected)
        step = piece_bytes(expected)
        fd, name = tempfile.mkstemp(dir=self.root / TEMP_DIR)
        temp = Path(name)
        try:
            digest = hashlib.sha256()
            piece = hashlib.sha256()
            pieces = bytearray()
            in_piece = 0
            size = 0

            def feed(block: Any) -> None:
                nonlocal piece, in_piece, size
                digest.update(block)
                piece.update(block)
                in_piece += len(block)
                size += len(block)
                if in_piece == step:
                    pieces.extend(piece.digest())
                    piece = hashlib.sha256()
                    in_piece = 0

            with os.fdopen(fd, "wb") as target:
                if isinstance(source, os.PathLike):
                    with open(source, "rb") as reader:
                        while block := reader.read(COPY_BLOCK_BYTES):
                            self._check_size(size + len(block))
                            feed(block)
                            target.write(block)
                else:
                    view = memoryview(source).cast("B")
                    for start in range(0, len(view), COPY_BLOCK_BYTES):
                        chunk = view[start : start + COPY_BLOCK_BYTES]
                        feed(chunk)
                        target.write(chunk)
                if size != expected:
                    raise ValueError("the blob source changed during the put")
                if in_piece:
                    pieces.extend(piece.digest())
                target.flush()
                os.fsync(target.fileno())
        except BaseException:
            temp.unlink(missing_ok=True)
            raise
        return temp, BlobRef(digest.hexdigest(), size), bytes(pieces)

    def _check_size(self, size: int) -> None:
        if size > self._max_blob_bytes:
            raise BlobTooLargeError(f"blob exceeds max_blob_bytes ({self._max_blob_bytes})")

    def _write_pieces(self, sha256: str, pieces: bytes) -> None:
        fd, name = tempfile.mkstemp(dir=self.root / TEMP_DIR)
        try:
            with os.fdopen(fd, "wb") as target:
                target.write(pieces)
                target.flush()
                os.fsync(target.fileno())
            os.chmod(name, 0o400)
            target_path = self.pieces_path(sha256)
            os.replace(name, target_path)
        except BaseException:
            Path(name).unlink(missing_ok=True)
            raise
        _sync_directory(target_path.parent)

    def install(self, source: Path, ref: BlobRef, pieces: bytes) -> Path:
        """Move a verified temporary or partial file to its object path, read-only.

        The piece list is written first, so an object never exists without its list.
        """

        self._require_open()
        target = self.object_path(ref.sha256)
        if target.exists():
            source.unlink(missing_ok=True)
            return target
        self._write_pieces(ref.sha256, pieces)
        ensure_private_dir(target.parent, error=NetworkConfigError, label="blob directory")
        os.chmod(source, 0o400)
        os.replace(source, target)
        _sync_directory(target.parent)
        return target

    def piece_list(self, ref: BlobRef) -> bytes:
        """The piece list of an object; rebuilt from the object when its file is missing."""

        path = self.pieces_path(ref.sha256)
        expected = piece_count(ref.size) * PIECE_DIGEST_BYTES
        try:
            data = path.read_bytes()
        except FileNotFoundError:
            data = b""
        if len(data) == expected:
            return data
        pieces = bytearray()
        try:
            with open(self.object_path(ref.sha256), "rb") as handle:
                for index in range(piece_count(ref.size)):
                    _, length = piece_range(ref.size, index)
                    pieces += hashlib.sha256(handle.read(length)).digest()
        except FileNotFoundError:
            raise BlobNotFoundError("blob not found") from None
        self._unlink_read_only(path)
        self._write_pieces(ref.sha256, bytes(pieces))
        return bytes(pieces)

    def open_partial(self, ref: BlobRef) -> None:
        """Create the partial file of ``ref``; cut it to ``ref.size`` when it is longer."""

        self._require_open()
        path = self.partial_path(ref.sha256)
        flags = os.O_WRONLY | os.O_CREAT | getattr(os, "O_BINARY", 0)
        os.close(os.open(path, flags, 0o600))
        if path.stat().st_size > ref.size:
            os.truncate(path, ref.size)

    def write_piece(self, sha256: str, offset: int, data: bytes) -> None:
        with open(self.partial_path(sha256), "r+b") as handle:
            handle.seek(offset)
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())

    def verified_pieces(self, ref: BlobRef, pieces: bytes) -> set[int]:
        """The pieces that the partial file of ``ref`` already holds with the right digest."""

        found: set[int] = set()
        path = self.partial_path(ref.sha256)
        try:
            available = path.stat().st_size
        except FileNotFoundError:
            return found
        with open(path, "rb") as handle:
            for index in range(piece_count(ref.size)):
                offset, length = piece_range(ref.size, index)
                if offset + length > available:
                    break
                handle.seek(offset)
                digest = hashlib.sha256(handle.read(length)).digest()
                start = index * PIECE_DIGEST_BYTES
                if digest == pieces[start : start + PIECE_DIGEST_BYTES]:
                    found.add(index)
        return found

    def partial_matches(self, ref: BlobRef) -> bool:
        path = self.partial_path(ref.sha256)
        digest = hashlib.sha256()
        size = 0
        try:
            with open(path, "r+b") as handle:
                os.fsync(handle.fileno())
                while block := handle.read(COPY_BLOCK_BYTES):
                    size += len(block)
                    digest.update(block)
        except FileNotFoundError:
            return False
        return size == ref.size and digest.hexdigest() == ref.sha256

    def remove_partial(self, sha256: str) -> None:
        self.partial_path(sha256).unlink(missing_ok=True)

    @staticmethod
    def _unlink_read_only(path: Path) -> bool:
        try:
            # Objects are read-only; Windows refuses to delete a read-only file.
            os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)
        except FileNotFoundError:
            return False
        path.unlink(missing_ok=True)
        return True

    def remove_object(self, sha256: str) -> None:
        self._unlink_read_only(self.object_path(sha256))
        self._unlink_read_only(self.pieces_path(sha256))

    def clear(self) -> None:
        """Delete every object, piece list, and partial file. The caller deletes the records."""

        for name in (OBJECTS_DIR, PIECES_DIR, PARTIAL_DIR, TEMP_DIR):
            folder = self.root / name
            if folder.is_dir():
                for entry in folder.rglob("*"):
                    if entry.is_file():
                        self._unlink_read_only(entry)

    def read_range(self, sha256: str, offset: int, length: int) -> bytes:
        try:
            with open(self.object_path(sha256), "rb") as handle:
                handle.seek(offset)
                data = handle.read(length)
        except FileNotFoundError:
            raise BlobNotFoundError("blob not found") from None
        if len(data) != length:
            raise BlobNotFoundError("blob not found")
        return data

    # -- record methods (writes run in a worker thread) ---------------------------------------

    def _holder_id(self, sha256: str, tenant_key: str) -> str:
        return str(uuid.uuid5(HOLDER_NAMESPACE, f"{self._runtime.node_id}:{sha256}:{tenant_key}"))

    def record(self, ref: BlobRef, tenant: str | None) -> None:
        key = _tenant_key(tenant)
        with self._runtime.boundary() as db:
            inserted = db.execute(
                sqlite_insert(BLOBS_TABLE)
                .values(
                    sha256=ref.sha256,
                    tenant=key,
                    size=ref.size,
                    pinned=False,
                    recorded_at=time.time(),
                )
                .on_conflict_do_nothing(index_elements=["sha256", "tenant"])
            ).rowcount
            if inserted == 1:
                write_framework_row(
                    db,
                    BLOB_HOLDERS_TABLE.name,
                    {
                        "id": self._holder_id(ref.sha256, key),
                        "node_id": self._runtime.node_id,
                        "sha256": ref.sha256,
                        "tenant": tenant,
                        "size": ref.size,
                    },
                    tenant=tenant,
                )

    def holders(self, sha256: str, scope: str | None) -> tuple[str, ...]:
        """The other nodes that hold the blob, in ``scope``."""

        query = select(BLOB_HOLDERS_TABLE.c.node_id).where(
            BLOB_HOLDERS_TABLE.c.sha256 == sha256,
            BLOB_HOLDERS_TABLE.c.node_id != self._runtime.node_id,
        )
        if scope is not None:
            query = query.where(
                or_(BLOB_HOLDERS_TABLE.c.tenant.is_(None), BLOB_HOLDERS_TABLE.c.tenant == scope)
            )
        with self._runtime.session() as db:
            return tuple(sorted({row[0] for row in db.execute(query)}))

    def visible(self, sha256: str, scope: str | None) -> int | None:
        """The size of a blob that local code in ``scope`` may use, or ``None``."""

        query = select(BLOBS_TABLE.c.size).where(BLOBS_TABLE.c.sha256 == sha256)
        if scope is not None:
            query = query.where(BLOBS_TABLE.c.tenant.in_(("", scope)))
        with self._runtime.session() as db:
            size = db.execute(query.limit(1)).scalar_one_or_none()
        if size is None or not self.has_object(sha256):
            return None
        return int(size)

    def grant(self, sha256: str, scope: str | None) -> tuple[int, str | None] | None:
        """The size and tenant under which a peer reading in ``scope`` may read the blob."""

        keys = ("",) if scope is None else ("", scope)
        query = (
            select(BLOBS_TABLE.c.size, BLOBS_TABLE.c.tenant)
            .where(BLOBS_TABLE.c.sha256 == sha256, BLOBS_TABLE.c.tenant.in_(keys))
            .order_by(BLOBS_TABLE.c.tenant)
            .limit(1)
        )
        with self._runtime.session() as db:
            row = db.execute(query).first()
        if row is None:
            return None
        return int(row[0]), _tenant_value(row[1])

    def set_pinned(self, sha256: str, scope: str | None, pinned: bool) -> bool:
        """Pin or unpin the records visible in ``scope``; return whether any record matched."""

        keys = ("",) if scope is None else ("", scope)
        with self._runtime.boundary() as db:
            matched = db.execute(
                update(BLOBS_TABLE)
                .where(BLOBS_TABLE.c.sha256 == sha256, BLOBS_TABLE.c.tenant.in_(keys))
                .values(pinned=pinned)
            ).rowcount
        return bool(matched > 0)

    def usage(self) -> int:
        """Bytes of the distinct objects this node records."""

        query = select(func.coalesce(func.sum(literal_column("size")), 0)).select_from(
            select(BLOBS_TABLE.c.sha256, func.max(BLOBS_TABLE.c.size).label("size"))
            .group_by(BLOBS_TABLE.c.sha256)
            .subquery()
        )
        with self._runtime.session() as db:
            return int(db.execute(query).scalar_one())

    def collectable(self) -> list[tuple[str, int]]:
        """Unpinned digests whose every record another node serves, oldest first, with size.

        A holder serves a record when it holds the blob without a tenant, or in the tenant of
        the record: a reader in a tenant reads only that tenant's blobs and blobs without one.
        """

        record = BLOBS_TABLE.alias("record")
        holder = BLOB_HOLDERS_TABLE
        served = (
            select(holder.c.id)
            .where(
                holder.c.sha256 == record.c.sha256,
                holder.c.node_id != self._runtime.node_id,
                or_(
                    holder.c.tenant.is_(None),
                    and_(record.c.tenant != "", holder.c.tenant == record.c.tenant),
                ),
            )
            .exists()
        )
        unserved = (
            select(record.c.sha256).where(record.c.sha256 == BLOBS_TABLE.c.sha256, ~served).exists()
        )
        query = (
            select(BLOBS_TABLE.c.sha256, func.max(BLOBS_TABLE.c.size))
            .where(~unserved)
            .group_by(BLOBS_TABLE.c.sha256)
            .having(func.max(BLOBS_TABLE.c.pinned) == 0)
            .order_by(func.min(BLOBS_TABLE.c.recorded_at), BLOBS_TABLE.c.sha256)
        )
        with self._runtime.session() as db:
            return [(str(row[0]), int(row[1])) for row in db.execute(query)]

    def forget_all(self, sha256: str) -> bool:
        """Delete every record of a digest that is still unpinned; return whether any was deleted."""

        with self._runtime.boundary() as db:
            rows = db.execute(
                select(BLOBS_TABLE.c.tenant, BLOBS_TABLE.c.pinned).where(
                    BLOBS_TABLE.c.sha256 == sha256
                )
            ).all()
            if not rows or any(row[1] for row in rows):
                return False
            db.execute(delete(BLOBS_TABLE).where(BLOBS_TABLE.c.sha256 == sha256))
            self._forget_holders(db, sha256, [row[0] for row in rows])
        return True

    def forget(self, sha256: str, scope: str | None) -> tuple[bool, bool]:
        """Delete records; return whether any was removed and whether any record is left."""

        keys = select(BLOBS_TABLE.c.tenant).where(BLOBS_TABLE.c.sha256 == sha256)
        statement = delete(BLOBS_TABLE).where(BLOBS_TABLE.c.sha256 == sha256)
        if scope is not None:
            keys = keys.where(BLOBS_TABLE.c.tenant == scope)
            statement = statement.where(BLOBS_TABLE.c.tenant == scope)
        with self._runtime.boundary() as db:
            deleted = [row[0] for row in db.execute(keys)]
            db.execute(statement)
            self._forget_holders(db, sha256, deleted)
            left = db.execute(
                select(func.count()).select_from(BLOBS_TABLE).where(BLOBS_TABLE.c.sha256 == sha256)
            ).scalar_one()
        return bool(deleted), left > 0

    def _forget_holders(self, db: Any, sha256: str, keys: Iterable[str]) -> None:
        for key in keys:
            delete_framework_row(
                db,
                BLOB_HOLDERS_TABLE.name,
                self._holder_id(sha256, key),
                tenant=_tenant_value(key),
            )


__all__ = ["BlobStore"]
