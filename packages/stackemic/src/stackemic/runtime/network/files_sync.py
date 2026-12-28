"""Synchronize the files of the shared locations between the nodes of a network.

A local write puts the bytes in the blob store and records the file in the replicated file
index ``_stackemic_files``. A remote change of the index makes the disk equal to the row.
"""

from __future__ import annotations

import asyncio
import logging
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any, Mapping, Sequence

from sqlalchemy import select

from stackemic.core.contracts.changes import RowChange
from stackemic.files import disk
from stackemic.files.api import FileInfo, FilesAPI, file_row_id
from stackemic.files.errors import FilePathError
from stackemic.files.paths import relative_parts, tenant_parts
from stackemic.mesh.blobs import BlobRef
from stackemic.mesh.schema import FILES_TABLE

if TYPE_CHECKING:
    from .runtime import NetworkRuntime

logger = logging.getLogger("stackemic.files.sync")

MAX_RETRY_SECONDS = 30.0
TENANTS_FOLDER = "_tenants"


class FileSync:
    """Record local file writes and deletes in the file index, and install remote files."""

    def __init__(self, runtime: NetworkRuntime, files: FilesAPI) -> None:
        self._runtime = runtime
        self._files = files
        self._started = False
        self._pending: set[str] = set()
        self._retries: dict[str, tuple[float, float]] = {}
        self._wake = asyncio.Event()
        self._warned: set[str] = set()

    # -- local changes ------------------------------------------------------------------------

    async def wrote(self, location: str, path: str, tenant: str | None, info: FileInfo) -> None:
        """Put the bytes of a written file in the blob store, then record the file."""

        if not self._started:
            return
        parts = relative_parts(path)
        source = self._files.path_for(location, parts, tenant)
        ref = await self._runtime.blobs.put(source, scope=tenant)
        await asyncio.to_thread(self._upsert, location, tenant, path, ref.sha256, ref.size)

    async def deleted(self, location: str, path: str, tenant: str | None) -> None:
        if not self._started:
            return
        await asyncio.to_thread(self._mark_deleted, location, tenant, path)

    def _find(self, session: Any, row_id: str) -> Mapping[str, Any] | None:
        row: Mapping[str, Any] | None = (
            session.execute(select(FILES_TABLE).where(FILES_TABLE.c.id == row_id))
            .mappings()
            .first()
        )
        return row

    def _upsert(self, location: str, tenant: str | None, path: str, sha256: str, size: int) -> None:
        # Imported here: state_rows imports the replication capture, which this package loads.
        from stackemic.runtime.state_rows import insert_row, update_row

        row_id = file_row_id(location, tenant, path)
        with self._runtime.boundary() as session:
            row = self._find(session, row_id)
            if row is None:
                insert_row(
                    session,
                    FILES_TABLE,
                    {
                        "id": row_id,
                        "location": location,
                        "tenant": tenant,
                        "path": path,
                        "sha256": sha256,
                        "size": size,
                        "deleted": False,
                        "updated_at": time.time(),
                    },
                    tenant=tenant,
                )
            elif row["sha256"] != sha256 or row["size"] != size or row["deleted"]:
                update_row(
                    session,
                    FILES_TABLE,
                    row_id,
                    {"sha256": sha256, "size": size, "deleted": False, "updated_at": time.time()},
                    tenant=tenant,
                )

    def _mark_deleted(self, location: str, tenant: str | None, path: str) -> None:
        from stackemic.runtime.state_rows import update_row

        row_id = file_row_id(location, tenant, path)
        with self._runtime.boundary() as session:
            row = self._find(session, row_id)
            if row is not None and not row["deleted"]:
                update_row(
                    session,
                    FILES_TABLE,
                    row_id,
                    {"deleted": True, "updated_at": time.time()},
                    tenant=tenant,
                )

    # -- remote changes -----------------------------------------------------------------------

    def applied(self, changes: Sequence[RowChange]) -> None:
        """Queue the file index rows that remote changes touched."""

        queued = False
        for change in changes:
            if change.table == FILES_TABLE.name:
                self._pending.add(change.row_id)
                queued = True
        if queued:
            self._wake.set()

    def _row(self, row_id: str) -> dict[str, Any] | None:
        with self._runtime.session() as session:
            row = self._find(session, row_id)
            return None if row is None else dict(row)

    def _target(self, row: Mapping[str, Any]) -> tuple[Path, tuple[str, ...]]:
        """The location folder and the folder segments of the file of ``row``."""

        root = self._files.locations()[row["location"]]
        tenant = row["tenant"]
        if tenant is not None and len(relative_parts(tenant)) != 1:
            raise FilePathError("file index row has an invalid tenant")
        return root, (*tenant_parts(tenant), *relative_parts(row["path"]))

    async def _materialize(self, row_id: str) -> None:
        while True:
            row = await asyncio.to_thread(self._row, row_id)
            if row is None:
                return
            location = row["location"]
            if location not in self._files.locations() or not self._files._shared(
                location, row["path"]
            ):
                # One warning per location: a local folder can hold any number of remote files.
                if location not in self._warned:
                    self._warned.add(location)
                    logger.warning(
                        "files of the location %r are local on this node, first %r; "
                        "they are not installed",
                        location,
                        row["path"],
                    )
                return
            root, parts = self._target(row)
            if row["deleted"]:
                await self._files.uninstall(location, parts)
                return
            found = await asyncio.to_thread(disk.digest, root, parts)
            if found is not None and found.size == row["size"] and found.sha256 == row["sha256"]:
                return
            source = await self._runtime.blobs.fetch(
                BlobRef(row["sha256"], row["size"]), scope=row["tenant"], nodes=None
            )
            await self._files.install(location, parts, source)
            again = await asyncio.to_thread(self._row, row_id)
            if again is None or again["sha256"] == row["sha256"]:
                return

    # -- start --------------------------------------------------------------------------------

    def _shared_roots(self) -> list[tuple[str, Path]]:
        locations = self._files.locations()
        shared = self._runtime.app.config.network.shared_locations()
        return [(name, locations[name]) for name in shared if name in locations]

    def _local_files(self, root: Path) -> list[tuple[str | None, tuple[str, ...]]]:
        """Each file of a location folder as ``(tenant, relative segments)``."""

        found: list[tuple[str | None, tuple[str, ...]]] = [
            (None, parts) for parts in disk.walk(root, (), recursive=True)
        ]
        tenants_dir = root / TENANTS_FOLDER
        if tenants_dir.is_dir() and not tenants_dir.is_symlink():
            for entry in sorted(tenants_dir.iterdir()):
                if entry.is_dir() and not entry.is_symlink():
                    found.extend(
                        (entry.name, parts)
                        for parts in disk.walk(root, (TENANTS_FOLDER, entry.name), recursive=True)
                    )
        return found

    def _shared_files(
        self, location: str, root: Path
    ) -> list[tuple[str | None, str, tuple[str, ...]]]:
        """Each shared file on the disk of a location: tenant, path, and folder segments."""

        found: list[tuple[str | None, str, tuple[str, ...]]] = []
        if not root.is_dir():
            return found
        for tenant, parts in self._local_files(root):
            path = "/".join(parts)
            try:
                relative_parts(path)
                if tenant is not None:
                    relative_parts(tenant)
                if self._files._shared(location, path):
                    found.append((tenant, path, (*tenant_parts(tenant), *parts)))
            except FilePathError:
                continue
        return found

    def shared_files(self) -> list[tuple[str, tuple[str, ...]]]:
        """Every file that a start on a network would send: its location and folder segments."""

        return [
            (location, full)
            for location, root in self._shared_roots()
            for _, _, full in self._shared_files(location, root)
        ]

    async def reconcile(self) -> None:
        """Record the shared files that have no row or that changed; queue the missing files."""

        for location, root in self._shared_roots():
            for tenant, path, full in await asyncio.to_thread(self._shared_files, location, root):
                try:
                    await self._reconcile_file(location, root, tenant, path, full)
                except FilePathError:
                    continue
                except Exception:
                    logger.warning("recording a local file failed: %s", path, exc_info=True)
        await asyncio.to_thread(self._queue_missing)
        if self._pending:
            self._wake.set()

    async def _reconcile_file(
        self, location: str, root: Path, tenant: str | None, path: str, full: tuple[str, ...]
    ) -> None:
        row = await asyncio.to_thread(self._row, file_row_id(location, tenant, path))
        metadata = await asyncio.to_thread(disk.stat, root, full)
        if metadata is None:
            return
        if (
            row is not None
            and not row["deleted"]
            and row["size"] == metadata.st_size
            and metadata.st_mtime <= row["updated_at"]
        ):
            return
        found = await asyncio.to_thread(disk.digest, root, full)
        if found is None:
            return
        if row is not None and not row["deleted"] and row["sha256"] == found.sha256:
            return
        ref = await self._runtime.blobs.put(
            self._files.path_for(location, relative_parts(path), tenant), scope=tenant
        )
        await asyncio.to_thread(self._upsert, location, tenant, path, ref.sha256, ref.size)

    def _queue_missing(self) -> None:
        shared = {name: root for name, root in self._shared_roots()}
        if not shared:
            return
        with self._runtime.session() as session:
            rows = [
                dict(row)
                for row in session.execute(
                    select(FILES_TABLE).where(
                        FILES_TABLE.c.deleted.is_(False), FILES_TABLE.c.location.in_(list(shared))
                    )
                )
                .mappings()
                .all()
            ]
        for row in rows:
            try:
                root, parts = self._target(row)
            except (FilePathError, KeyError):
                continue
            metadata = disk.stat(root, parts)
            if metadata is None or metadata.st_size != row["size"]:
                self._pending.add(row["id"])

    # -- loop ---------------------------------------------------------------------------------

    async def run(self) -> None:
        self._started = True
        interval = float(self._runtime.config.sync_interval_seconds)
        try:
            try:
                await self.reconcile()
            except Exception:
                logger.warning("file reconciliation failed", exc_info=True)
            while True:
                try:
                    async with asyncio.timeout(interval):
                        await self._wake.wait()
                except asyncio.TimeoutError:
                    pass
                self._wake.clear()
                now = time.monotonic()
                batch = set(self._pending)
                self._pending.clear()
                batch.update(row_id for row_id, (due, _) in self._retries.items() if due <= now)
                for row_id in sorted(batch):
                    try:
                        await self._materialize(row_id)
                    except asyncio.CancelledError:
                        raise
                    except Exception:
                        previous = self._retries.get(row_id)
                        delay = interval if previous is None else previous[1] * 2
                        delay = min(MAX_RETRY_SECONDS, max(interval, delay))
                        self._retries[row_id] = (time.monotonic() + delay, delay)
                        logger.warning(
                            "installing a synchronized file failed; retrying in %.1f s",
                            delay,
                            exc_info=True,
                        )
                    else:
                        self._retries.pop(row_id, None)
        finally:
            self._started = False


__all__ = ["FileSync"]
