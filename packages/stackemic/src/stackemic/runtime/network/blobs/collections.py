"""Directory trees as blob collections: put a tree, read its manifest, fetch it staged."""

from __future__ import annotations

import asyncio
import os
import shutil
import stat
import uuid
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING

from stackemic.mesh import BlobCollection, BlobRef, CollectionEntry
from stackemic.mesh.collections import (
    MAX_COLLECTION_BYTES,
    decode_collection,
    encode_collection,
    validate_entry_path,
)

if TYPE_CHECKING:
    from .service import BlobService

TREE_FETCH_CONCURRENCY = 4


def scan_tree(directory: Path) -> list[tuple[str, Path | None, bool]]:
    """``(relative path, file path or None for an empty directory, executable)``, sorted."""

    root = Path(directory)
    if not root.is_dir() or root.is_symlink():
        raise ValueError(f"put_tree needs a directory: {root}")
    found: list[tuple[str, Path | None, bool]] = []
    for current, directories, files in os.walk(root):
        directories.sort()
        here = Path(current)
        # os.walk lists a symbolic link to a directory among the directories and never follows
        # it; it is checked like any other entry so that it is refused.
        for name in sorted(files) + [name for name in directories if (here / name).is_symlink()]:
            path = here / name
            mode = path.lstat().st_mode
            if not stat.S_ISREG(mode):
                raise ValueError(f"put_tree accepts only regular files and directories: {path}")
            found.append((path.relative_to(root).as_posix(), path, bool(mode & 0o111)))
        if not files and not directories and here != root:
            found.append((here.relative_to(root).as_posix(), None, False))
    return sorted(found, key=lambda item: item[0])


async def put_tree(service: BlobService, directory: Path, *, scope: str | None) -> BlobRef:
    entries: list[CollectionEntry] = []
    for relative, path, executable in await asyncio.to_thread(scan_tree, directory):
        if path is None:
            entries.append(CollectionEntry(validate_entry_path(relative), None))
        else:
            ref = await service.put(path, scope=scope)
            entries.append(CollectionEntry(validate_entry_path(relative), ref, executable))
    manifest = encode_collection(BlobCollection(tuple(entries)))
    return await service.put(manifest, scope=scope)


def read_collection(service: BlobService, ref: BlobRef, *, scope: str | None) -> BlobCollection:
    """Read a manifest that this node holds."""

    path = service.path(ref.sha256, scope=scope)
    if ref.size > MAX_COLLECTION_BYTES:
        raise ValueError("collection manifest exceeds 16 MiB")
    return decode_collection(path.read_bytes())


async def fetch_tree(
    service: BlobService,
    ref: BlobRef,
    destination: Path,
    *,
    scope: str | None,
    nodes: Sequence[str] | None,
) -> Path:
    destination = Path(destination)
    if destination.exists():
        raise FileExistsError(str(destination))
    await service.fetch(ref, scope=scope, nodes=nodes)
    collection = await asyncio.to_thread(read_collection, service, ref, scope=scope)
    gate = asyncio.Semaphore(TREE_FETCH_CONCURRENCY)

    async def one(entry: CollectionEntry) -> None:
        assert entry.ref is not None
        async with gate:
            await service.fetch(entry.ref, scope=scope, nodes=nodes)

    await asyncio.gather(*(one(entry) for entry in collection.entries if entry.ref is not None))
    staging = destination.parent / f".{destination.name}.staging-{uuid.uuid4().hex}"
    try:
        await asyncio.to_thread(_materialize, service, collection, staging, scope)
        os.replace(staging, destination)
    except BaseException:
        await asyncio.to_thread(shutil.rmtree, staging, True)
        raise
    return destination


def _materialize(
    service: BlobService, collection: BlobCollection, staging: Path, scope: str | None
) -> None:
    staging.mkdir(mode=0o700)
    for entry in collection.entries:
        target = staging.joinpath(*entry.path.split("/"))
        if entry.ref is None:
            target.mkdir(parents=True, exist_ok=True)
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(service.path(entry.ref.sha256, scope=scope), target)
        os.chmod(target, 0o755 if entry.executable else 0o644)
    os.chmod(staging, 0o755)


__all__ = ["TREE_FETCH_CONCURRENCY", "fetch_tree", "put_tree", "read_collection", "scan_tree"]
