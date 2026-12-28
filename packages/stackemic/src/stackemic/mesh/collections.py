"""Collections: a manifest blob that names the file blobs of a directory tree."""

from __future__ import annotations

import json
from collections.abc import Iterable
from dataclasses import dataclass

from .blobs import BlobRef
from .certificates import canonical_bytes

COLLECTION_FORMAT = "stackemic.collection.v1"
MAX_COLLECTION_ENTRIES = 100_000
MAX_COLLECTION_BYTES = 16 * 1024 * 1024
MAX_ENTRY_PATH_LENGTH = 1024


def validate_entry_path(path: object) -> str:
    if not isinstance(path, str) or not 0 < len(path) <= MAX_ENTRY_PATH_LENGTH:
        raise ValueError("collection path must be a non-empty string of at most 1024 characters")
    if path.startswith("/") or "\\" in path or "\x00" in path or ":" in path:
        raise ValueError(f"collection path must be relative POSIX without ':': {path!r}")
    if any(part in ("", ".", "..") for part in path.split("/")):
        raise ValueError(f"collection path has an empty, '.', or '..' segment: {path!r}")
    return path


@dataclass(frozen=True)
class CollectionEntry:
    """One file (with its blob) or one empty directory (``ref`` is ``None``) of a collection."""

    path: str
    ref: BlobRef | None
    executable: bool = False

    @property
    def is_directory(self) -> bool:
        return self.ref is None


@dataclass(frozen=True)
class BlobCollection:
    """The entries of a directory tree, sorted by path."""

    entries: tuple[CollectionEntry, ...]

    def __post_init__(self) -> None:
        paths = [entry.path for entry in self.entries]
        if len(paths) > MAX_COLLECTION_ENTRIES:
            raise ValueError("collection has too many entries")
        for path in paths:
            validate_entry_path(path)
        if paths != sorted(paths) or len(set(paths)) != len(paths):
            raise ValueError("collection entries must be sorted by path and unique")
        # Ancestors of the file entries and of all entries; linear in the number of entries.
        above_files = _ancestors(entry.path for entry in self.entries if not entry.is_directory)
        above_all = _ancestors(paths)
        for entry in self.entries:
            if entry.is_directory and entry.path in above_files:
                raise ValueError(f"directory entry {entry.path!r} has files below it")
            if not entry.is_directory and entry.path in above_all:
                raise ValueError(f"file entry {entry.path!r} is also a directory")


def _ancestors(paths: Iterable[str]) -> set[str]:
    found: set[str] = set()
    for path in paths:
        parts = path.split("/")
        for length in range(1, len(parts)):
            found.add("/".join(parts[:length]))
    return found


def encode_collection(collection: BlobCollection) -> bytes:
    entries = [
        {"path": entry.path, "directory": True}
        if entry.ref is None
        else {
            "path": entry.path,
            "sha256": entry.ref.sha256,
            "size": entry.ref.size,
            "executable": entry.executable,
        }
        for entry in collection.entries
    ]
    data = canonical_bytes({"format": COLLECTION_FORMAT, "entries": entries})
    if len(data) > MAX_COLLECTION_BYTES:
        raise ValueError("collection manifest exceeds 16 MiB")
    return data


def decode_collection(data: bytes) -> BlobCollection:
    if len(data) > MAX_COLLECTION_BYTES:
        raise ValueError("collection manifest exceeds 16 MiB")
    try:
        value = json.loads(data)
    except (ValueError, UnicodeDecodeError) as error:
        raise ValueError("collection manifest is not valid JSON") from error
    if not isinstance(value, dict) or value.get("format") != COLLECTION_FORMAT:
        raise ValueError("blob is not a collection manifest")
    raw = value.get("entries")
    if not isinstance(raw, list):
        raise ValueError("collection manifest has no entries list")
    entries: list[CollectionEntry] = []
    for item in raw:
        if not isinstance(item, dict):
            raise ValueError("collection entry must be an object")
        if item.get("directory") is True:
            entries.append(CollectionEntry(validate_entry_path(item.get("path")), None))
            continue
        executable = item.get("executable", False)
        if not isinstance(executable, bool):
            raise ValueError("collection entry executable must be a boolean")
        entries.append(
            CollectionEntry(
                validate_entry_path(item.get("path")),
                BlobRef(item.get("sha256"), item.get("size")),  # type: ignore[arg-type]
                executable,
            )
        )
    return BlobCollection(tuple(entries))


__all__ = [
    "COLLECTION_FORMAT",
    "MAX_COLLECTION_BYTES",
    "MAX_COLLECTION_ENTRIES",
    "MAX_ENTRY_PATH_LENGTH",
    "BlobCollection",
    "CollectionEntry",
    "decode_collection",
    "encode_collection",
    "validate_entry_path",
]
