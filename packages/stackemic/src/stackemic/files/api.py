"""The application files API: a location name and a relative path."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any, AsyncIterator, BinaryIO, Callable, Mapping, TypeVar

import anyio
import anyio.to_thread

from stackemic.core.contracts.config import NetworkSpec
from stackemic.core.identity.tenancy import current_tenant
from stackemic.core.session import Session

from . import disk
from .config import APP_LOCATIONS, SITE_LOCATIONS, Files
from .errors import FileLocationError, FileLocationReadOnly, FilesTransactionError
from .locations import resolve_locations
from .paths import relative_parts, tenant_parts

T = TypeVar("T")


@dataclass(frozen=True)
class FileInfo:
    location: str
    path: str
    size: int
    sha256: str


def file_row_id(location: str, tenant: str | None, path: str) -> str:
    """The primary key of a row of the network file index."""

    return hashlib.sha256(f"{location}\0{tenant or ''}\0{path}".encode()).hexdigest()


class FilesAPI:
    """The files of one application: a location name and a relative path, on every platform."""

    def __init__(self, config: Files, locations: Mapping[str, Path]) -> None:
        self.config = config
        self._locations = locations
        self._sync: Any | None = None
        self._scopes: NetworkSpec | None = None
        self._locks: dict[tuple[str, str], asyncio.Lock] = {}

    def bind_sync(self, sync: Any) -> None:
        self._sync = sync

    def bind_scopes(self, spec: NetworkSpec | None) -> None:
        self._scopes = spec

    def _shared(self, location: str, path: str) -> bool:
        """True when the file goes to peers: its resolved network scope is not local."""
        return self._scopes is not None and self._scopes.file_scope(location, path) != "local"

    def locations(self) -> Mapping[str, Path]:
        return self._locations

    def _root(self, location: str) -> Path:
        try:
            return self._locations[location]
        except KeyError:
            raise FileLocationError(f"Unknown file location: {location!r}") from None

    def _parts(self, path: str, *, allow_empty: bool = False) -> tuple[str, ...]:
        return relative_parts(path, allow_empty=allow_empty)

    def path(self, location: str, path: str) -> Path:
        root = self._root(location)
        parts = (*tenant_parts(current_tenant()), *self._parts(path))
        return root.joinpath(*parts)

    def path_for(self, location: str, parts: tuple[str, ...], tenant: str | None) -> Path:
        """The absolute path of a file by its location, relative segments, and tenant."""

        return self._root(location).joinpath(*tenant_parts(tenant), *parts)

    def watch_root(
        self, location: str, path: str, tenant: str | None
    ) -> tuple[Path, tuple[str, ...]]:
        """The location folder and the segments of a watched folder below it."""

        return self._root(location), (*tenant_parts(tenant), *self._parts(path, allow_empty=True))

    def _lock(self, location: str, parts: tuple[str, ...]) -> asyncio.Lock:
        key = (location, "/".join(parts))
        lock = self._locks.get(key)
        if lock is None:
            lock = self._locks[key] = asyncio.Lock()
        return lock

    def _check_writable(self, operation: str, location: str, path: str) -> None:
        if location in SITE_LOCATIONS:
            raise FileLocationReadOnly(f"The location {location!r} is read-only")
        if self._shared(location, path) and Session.holds_write_transaction():
            raise FilesTransactionError(
                f"files.{operation} on the shared file '{location}/{path}' needs the database "
                "writer, and this request holds uncommitted writes; call it before the "
                "request writes rows, or after Session.commit() commits them"
            )

    async def _run(self, function: Callable[..., T], *args: Any, **kwargs: Any) -> T:
        result: T = await anyio.to_thread.run_sync(lambda: function(*args, **kwargs))
        return result

    async def write(self, location: str, path: str, content: bytes | str | BinaryIO) -> FileInfo:
        root = self._root(location)
        rel = self._parts(path)
        self._check_writable("write", location, "/".join(rel))
        tenant = current_tenant()
        parts = (*tenant_parts(tenant), *rel)
        source = content.encode("utf-8") if isinstance(content, str) else content
        async with self._lock(location, parts):
            await self._run(disk.ensure_root, root)
            written = await self._run(disk.write_atomic, root, parts, source)
        info = FileInfo(location, "/".join(rel), written.size, written.sha256)
        if self._sync is not None and self._shared(location, "/".join(rel)):
            await self._sync.wrote(location, "/".join(rel), tenant, info)
        return info

    async def read(self, location: str, path: str) -> bytes:
        root = self._root(location)
        parts = (*tenant_parts(current_tenant()), *self._parts(path))
        return await self._run(disk.read_bytes, root, parts)

    @contextlib.asynccontextmanager
    async def open(self, location: str, path: str) -> AsyncIterator[anyio.AsyncFile[bytes]]:
        root = self._root(location)
        parts = (*tenant_parts(current_tenant()), *self._parts(path))
        handle = await self._run(disk.open_read, root, parts)
        wrapped = anyio.wrap_file(handle)
        try:
            yield wrapped
        finally:
            await wrapped.aclose()

    async def exists(self, location: str, path: str) -> bool:
        root = self._root(location)
        parts = (*tenant_parts(current_tenant()), *self._parts(path))
        metadata = await self._run(disk.stat, root, parts)
        return metadata is not None

    async def list(
        self, location: str, prefix: str = "", *, recursive: bool = True
    ) -> tuple[str, ...]:
        root = self._root(location)
        prefix_parts = self._parts(prefix, allow_empty=True)
        parts = (*tenant_parts(current_tenant()), *prefix_parts)
        found = await self._run(disk.walk, root, parts, recursive=recursive)
        return tuple("/".join((*prefix_parts, *item)) for item in found)

    async def delete(self, location: str, path: str) -> bool:
        root = self._root(location)
        rel = self._parts(path)
        self._check_writable("delete", location, "/".join(rel))
        tenant = current_tenant()
        parts = (*tenant_parts(tenant), *rel)
        async with self._lock(location, parts):
            removed = await self._run(disk.remove, root, parts)
        if removed and self._sync is not None and self._shared(location, "/".join(rel)):
            await self._sync.deleted(location, "/".join(rel), tenant)
        return removed

    async def adopt(self, location: str, path: str) -> FileInfo:
        root = self._root(location)
        rel = self._parts(path)
        self._check_writable("adopt", location, "/".join(rel))
        tenant = current_tenant()
        parts = (*tenant_parts(tenant), *rel)
        async with self._lock(location, parts):
            found = await self._run(disk.digest, root, parts)
        if found is None:
            raise FileNotFoundError("/".join(rel))
        info = FileInfo(location, "/".join(rel), found.size, found.sha256)
        if self._sync is not None and self._shared(location, "/".join(rel)):
            await self._sync.wrote(location, "/".join(rel), tenant, info)
        return info

    def framework_dir(self, location: str, name: str) -> Path:
        if location not in APP_LOCATIONS:
            raise FileLocationError(
                f"framework_dir accepts only {', '.join(APP_LOCATIONS)}: {location!r}"
            )
        root = disk.ensure_root(self._root(location))
        target = root / "_stackemic" / name
        target.mkdir(parents=True, exist_ok=True, mode=0o700)
        return target

    async def install(self, location: str, parts: tuple[str, ...], source: Path) -> disk.DiskFile:
        """Install a file by atomic replace. The file sync of a shared location uses it."""
        root = self._root(location)
        async with self._lock(location, parts):
            await self._run(disk.ensure_root, root)
            return await self._run(disk.write_atomic, root, parts, source)

    async def uninstall(self, location: str, parts: tuple[str, ...]) -> bool:
        """Remove a file under the lock of ``write``. The file sync of a shared location uses it."""
        root = self._root(location)
        async with self._lock(location, parts):
            return await self._run(disk.remove, root, parts)


def build_files_api(instance: Any, value: Files | None) -> FilesAPI:
    config = value or Files()
    locations = resolve_locations(
        config,
        project_key=instance.project_key,
        mode=instance.mode,
        project_root=Path(instance.project_root),
    )
    return FilesAPI(config, locations)


__all__ = ["FileInfo", "FilesAPI", "build_files_api", "file_row_id"]
