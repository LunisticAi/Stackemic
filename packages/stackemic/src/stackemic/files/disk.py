"""Atomic, no-follow file operations below one location folder.

On POSIX every operation below the folder uses descriptor-relative, no-follow calls.
Elsewhere (Windows) the full path is resolved, must stay below the folder, and no existing
component may be a link or a reparse point.
"""

from __future__ import annotations

import errno
import hashlib
import os
import stat as stat_module
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

from .errors import FilePathError
from .paths import RESERVED_FIRST_SEGMENTS

_CHUNK = 1024 * 1024
_REPARSE_POINT = getattr(stat_module, "FILE_ATTRIBUTE_REPARSE_POINT", 0)


@dataclass(frozen=True)
class DiskFile:
    size: int
    sha256: str
    mtime: float


def _supports_secure_directory_operations() -> bool:
    return (
        os.name == "posix"
        and hasattr(os, "O_NOFOLLOW")
        and hasattr(os, "O_DIRECTORY")
        and all(
            operation in os.supports_dir_fd for operation in (os.open, os.mkdir, os.stat, os.unlink)
        )
    )


def _directory_flags() -> int:
    return (
        os.O_RDONLY
        | getattr(os, "O_DIRECTORY", 0)
        | getattr(os, "O_CLOEXEC", 0)
        | getattr(os, "O_NOFOLLOW", 0)
    )


def _file_flags() -> int:
    return os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)


def ensure_root(root: Path) -> Path:
    """Create the location folder and return its real path."""
    Path(root).mkdir(parents=True, exist_ok=True, mode=0o700)
    return Path(os.path.realpath(root))


# ---------------------------------------------------------------- POSIX branch


def _open_absolute_directory(path: str | Path, *, create: bool) -> int:
    absolute = Path(path)
    fd = os.open(absolute.anchor or os.path.sep, _directory_flags())
    try:
        for part in absolute.parts[1:]:
            fd = _descend(fd, part, create=create, message=f"Unsafe directory: {path}")
        return fd
    except BaseException:
        os.close(fd)
        raise


def _descend(fd: int, part: str, *, create: bool, message: str) -> int:
    """Open child folder `part` of `fd`, close `fd`, and return the child descriptor."""
    try:
        child_fd = os.open(part, _directory_flags(), dir_fd=fd)
    except FileNotFoundError:
        if not create:
            raise
        try:
            os.mkdir(part, mode=0o700, dir_fd=fd)
        except FileExistsError:
            pass
        try:
            child_fd = os.open(part, _directory_flags(), dir_fd=fd)
        except OSError as exc:
            if exc.errno in {errno.ELOOP, errno.ENOTDIR}:
                raise FilePathError(message) from exc
            raise
    except OSError as exc:
        if exc.errno in {errno.ELOOP, errno.ENOTDIR}:
            raise FilePathError(message) from exc
        raise
    os.close(fd)
    return child_fd


def _open_parent(root: Path, parts: tuple[str, ...], *, create: bool) -> tuple[int, str]:
    if not parts:
        raise FilePathError("file path must not be empty")
    fd = _open_absolute_directory(root, create=False)
    try:
        for part in parts[:-1]:
            fd = _descend(fd, part, create=create, message=f"Invalid file path: {'/'.join(parts)}")
        return fd, parts[-1]
    except BaseException:
        os.close(fd)
        raise


def _open_directory(root: Path, parts: tuple[str, ...]) -> int:
    fd = _open_absolute_directory(root, create=False)
    try:
        for part in parts:
            fd = _descend(fd, part, create=False, message=f"Invalid file path: {'/'.join(parts)}")
        return fd
    except BaseException:
        os.close(fd)
        raise


# ------------------------------------------------------------ Windows branch


def _is_link(metadata: os.stat_result) -> bool:
    if stat_module.S_ISLNK(metadata.st_mode):
        return True
    return bool(getattr(metadata, "st_file_attributes", 0) & _REPARSE_POINT)


def _checked_path(root: Path, parts: tuple[str, ...]) -> str:
    base = os.path.realpath(root)
    candidate = os.path.realpath(os.path.join(base, *parts))
    if os.path.commonpath([base, candidate]) != base:
        raise FilePathError(f"Invalid file path: {'/'.join(parts)}")
    current = base
    for part in parts:
        current = os.path.join(current, part)
        try:
            metadata = os.lstat(current)
        except FileNotFoundError:
            break
        if _is_link(metadata):
            raise FilePathError(f"Invalid file path: {'/'.join(parts)}")
    return os.path.join(base, *parts)


# ------------------------------------------------------------------ operations


def _copy(source: bytes | BinaryIO | Path, target: BinaryIO) -> tuple[int, str]:
    digest = hashlib.sha256()
    total = 0
    if isinstance(source, (bytes, bytearray, memoryview)):
        view = memoryview(source)
        for start in range(0, len(view), _CHUNK):
            piece = view[start : start + _CHUNK]
            target.write(piece)
            digest.update(piece)
            total += len(piece)
        return total, digest.hexdigest()
    if isinstance(source, Path):
        with open(source, "rb") as handle:
            return _copy(handle, target)
    while True:
        chunk = source.read(_CHUNK)
        if not chunk:
            break
        if isinstance(chunk, str):
            chunk = chunk.encode("utf-8")
        target.write(chunk)
        digest.update(chunk)
        total += len(chunk)
    return total, digest.hexdigest()


def _check_case(names: list[str], name: str, parts: tuple[str, ...]) -> None:
    folded = name.casefold()
    for other in names:
        if other != name and other.casefold() == folded:
            raise FilePathError(
                f"File name differs only in case from an existing entry: {'/'.join(parts)}"
            )


def write_atomic(root: Path, parts: tuple[str, ...], source: bytes | BinaryIO | Path) -> DiskFile:
    """Write the file through a stage file and an atomic replace."""
    if _supports_secure_directory_operations():
        return _write_secure(root, parts, source)
    return _write_checked(root, parts, source)


def _write_secure(root: Path, parts: tuple[str, ...], source: bytes | BinaryIO | Path) -> DiskFile:
    parent_fd, name = _open_parent(root, parts, create=True)
    stage = f".{name}.stage-{uuid.uuid4().hex}"
    created = False
    try:
        with os.scandir(parent_fd) as entries:
            _check_case([entry.name for entry in entries], name, parts)
        fd = os.open(
            stage,
            os.O_WRONLY
            | os.O_CREAT
            | os.O_EXCL
            | getattr(os, "O_CLOEXEC", 0)
            | getattr(os, "O_NOFOLLOW", 0),
            0o600,
            dir_fd=parent_fd,
        )
        created = True
        with os.fdopen(fd, "wb") as handle:
            size, sha = _copy(source, handle)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(stage, name, src_dir_fd=parent_fd, dst_dir_fd=parent_fd)
        created = False
        os.fsync(parent_fd)
        metadata = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
        return DiskFile(size=size, sha256=sha, mtime=metadata.st_mtime)
    finally:
        try:
            if created:
                try:
                    os.unlink(stage, dir_fd=parent_fd)
                except FileNotFoundError:
                    pass
        finally:
            os.close(parent_fd)


def _write_checked(root: Path, parts: tuple[str, ...], source: bytes | BinaryIO | Path) -> DiskFile:
    target = _checked_path(root, parts)
    parent = os.path.dirname(target)
    os.makedirs(parent, mode=0o700, exist_ok=True)
    _checked_path(root, parts)
    _check_case(os.listdir(parent), parts[-1], parts)
    stage = os.path.join(parent, f".{parts[-1]}.stage-{uuid.uuid4().hex}")
    created = False
    try:
        with open(stage, "xb") as handle:
            created = True
            size, sha = _copy(source, handle)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(stage, target)
        created = False
        return DiskFile(size=size, sha256=sha, mtime=os.lstat(target).st_mtime)
    finally:
        if created:
            try:
                os.remove(stage)
            except FileNotFoundError:
                pass


def open_read(root: Path, parts: tuple[str, ...]) -> BinaryIO:
    """Open a regular file for reading. Raises FileNotFoundError when missing."""
    if _supports_secure_directory_operations():
        parent_fd, name = _open_parent(root, parts, create=False)
        try:
            try:
                fd = os.open(name, _file_flags(), dir_fd=parent_fd)
            except OSError as exc:
                if exc.errno in {errno.ELOOP, errno.ENOTDIR}:
                    raise FilePathError(f"Invalid file path: {'/'.join(parts)}") from exc
                raise
        finally:
            os.close(parent_fd)
        handle = os.fdopen(fd, "rb")
    else:
        handle = open(_checked_path(root, parts), "rb")
    if not stat_module.S_ISREG(os.fstat(handle.fileno()).st_mode):
        handle.close()
        raise FilePathError(f"Not a regular file: {'/'.join(parts)}")
    return handle


def read_bytes(root: Path, parts: tuple[str, ...]) -> bytes:
    with open_read(root, parts) as handle:
        return handle.read()


def stat(root: Path, parts: tuple[str, ...]) -> os.stat_result | None:
    """The no-follow stat of an entry, or None when it is missing."""
    try:
        if _supports_secure_directory_operations():
            parent_fd, name = _open_parent(root, parts, create=False)
            try:
                metadata = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
            finally:
                os.close(parent_fd)
        else:
            metadata = os.lstat(_checked_path(root, parts))
    except (FileNotFoundError, NotADirectoryError):
        return None
    if _is_link(metadata):
        raise FilePathError(f"Invalid file path: {'/'.join(parts)}")
    return metadata


def digest(root: Path, parts: tuple[str, ...]) -> DiskFile | None:
    """Size, SHA-256, and mtime of a regular file, or None when it is missing."""
    try:
        handle = open_read(root, parts)
    except (FileNotFoundError, NotADirectoryError):
        return None
    with handle:
        sha = hashlib.sha256()
        size = 0
        while chunk := handle.read(_CHUNK):
            sha.update(chunk)
            size += len(chunk)
        return DiskFile(size=size, sha256=sha.hexdigest(), mtime=os.fstat(handle.fileno()).st_mtime)


def remove(root: Path, parts: tuple[str, ...]) -> bool:
    """Delete a regular file. Returns False when it is missing."""
    if _supports_secure_directory_operations():
        try:
            parent_fd, name = _open_parent(root, parts, create=False)
        except FileNotFoundError:
            return False
        try:
            try:
                metadata = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
            except FileNotFoundError:
                return False
            if not stat_module.S_ISREG(metadata.st_mode):
                raise FilePathError(f"Not a regular file: {'/'.join(parts)}")
            os.unlink(name, dir_fd=parent_fd)
            os.fsync(parent_fd)
            return True
        finally:
            os.close(parent_fd)
    path = _checked_path(root, parts)
    try:
        metadata = os.lstat(path)
    except FileNotFoundError:
        return False
    if not stat_module.S_ISREG(metadata.st_mode):
        raise FilePathError(f"Not a regular file: {'/'.join(parts)}")
    os.remove(path)
    return True


def _skip(name: str, level: tuple[str, ...], top: bool) -> bool:
    return name.startswith(".") or (top and not level and name in RESERVED_FIRST_SEGMENTS)


def walk(root: Path, parts: tuple[str, ...], *, recursive: bool) -> list[tuple[str, ...]]:
    """Regular files below `parts`, as segment tuples relative to `parts`, sorted."""
    found: list[tuple[str, ...]] = []
    if _supports_secure_directory_operations():
        try:
            fd = _open_directory(root, parts)
        except (FileNotFoundError, NotADirectoryError):
            return []
        try:
            _scan_secure(fd, (), recursive=recursive, top=not parts, found=found)
        finally:
            os.close(fd)
    else:
        path = _checked_path(root, parts)
        if not os.path.isdir(path):
            return []
        _scan_checked(path, (), recursive=recursive, top=not parts, found=found)
    return sorted(found)


def _scan_secure(
    fd: int, level: tuple[str, ...], *, recursive: bool, top: bool, found: list[tuple[str, ...]]
) -> None:
    with os.scandir(fd) as entries:
        listing = list(entries)
    for entry in listing:
        if _skip(entry.name, level, top):
            continue
        relative = (*level, entry.name)
        if entry.is_file(follow_symlinks=False):
            found.append(relative)
        elif recursive and entry.is_dir(follow_symlinks=False):
            child_fd = os.open(entry.name, _directory_flags(), dir_fd=fd)
            try:
                _scan_secure(child_fd, relative, recursive=True, top=top, found=found)
            finally:
                os.close(child_fd)


def _scan_checked(
    path: str, level: tuple[str, ...], *, recursive: bool, top: bool, found: list[tuple[str, ...]]
) -> None:
    with os.scandir(path) as entries:
        listing = list(entries)
    for entry in listing:
        if _skip(entry.name, level, top):
            continue
        if _is_link(entry.stat(follow_symlinks=False)):
            continue
        relative = (*level, entry.name)
        if entry.is_file(follow_symlinks=False):
            found.append(relative)
        elif recursive and entry.is_dir(follow_symlinks=False):
            _scan_checked(entry.path, relative, recursive=True, top=top, found=found)


@dataclass(frozen=True)
class ScanResult:
    """Stats of the regular files below a folder, relative to that folder."""

    files: dict[tuple[str, ...], tuple[int, int]]
    """Segment tuple -> (mtime_ns, size)."""
    dirs: frozenset[tuple[str, ...]]
    """The folders that the scan entered."""
    missing: bool
    over_limit: bool


class _Scan:
    def __init__(self, limit: int) -> None:
        self.limit = limit
        self.files: dict[tuple[str, ...], tuple[int, int]] = {}
        self.dirs: set[tuple[str, ...]] = set()
        self.over_limit = False

    def add_file(self, relative: tuple[str, ...], metadata: os.stat_result) -> bool:
        if len(self.files) >= self.limit:
            self.over_limit = True
            return False
        self.files[relative] = (metadata.st_mtime_ns, metadata.st_size)
        return True


def scan(root: Path, parts: tuple[str, ...], *, limit: int, recursive: bool = True) -> ScanResult:
    """Scan the regular files below `parts` with their stats; links and dotfiles are skipped.

    With `recursive=False`, only the direct files count, and no subfolder is opened or listed.
    A missing folder gives `missing=True`. More than `limit` files gives `over_limit=True`
    and stops the scan. Other `OSError` values propagate.
    """
    state = _Scan(limit)
    if _supports_secure_directory_operations():
        try:
            fd = _open_directory(root, parts)
        except (FileNotFoundError, NotADirectoryError):
            return ScanResult({}, frozenset(), True, False)
        try:
            _stat_secure(fd, (), recursive=recursive, top=not parts, state=state)
        finally:
            os.close(fd)
    else:
        path = _checked_path(root, parts)
        if not os.path.isdir(path):
            return ScanResult({}, frozenset(), True, False)
        _stat_checked(path, (), recursive=recursive, top=not parts, state=state)
    return ScanResult(state.files, frozenset(state.dirs), False, state.over_limit)


def _stat_secure(
    fd: int, level: tuple[str, ...], *, recursive: bool, top: bool, state: _Scan
) -> None:
    try:
        with os.scandir(fd) as entries:
            listing = list(entries)
    except FileNotFoundError:
        return
    for entry in listing:
        if state.over_limit:
            return
        if _skip(entry.name, level, top):
            continue
        relative = (*level, entry.name)
        try:
            if entry.is_file(follow_symlinks=False):
                state.add_file(relative, entry.stat(follow_symlinks=False))
            elif recursive and entry.is_dir(follow_symlinks=False):
                child_fd = os.open(entry.name, _directory_flags(), dir_fd=fd)
                try:
                    state.dirs.add(relative)
                    _stat_secure(child_fd, relative, recursive=True, top=top, state=state)
                finally:
                    os.close(child_fd)
        except FileNotFoundError:
            continue


def _stat_checked(
    path: str, level: tuple[str, ...], *, recursive: bool, top: bool, state: _Scan
) -> None:
    try:
        with os.scandir(path) as entries:
            listing = list(entries)
    except FileNotFoundError:
        return
    for entry in listing:
        if state.over_limit:
            return
        if _skip(entry.name, level, top):
            continue
        relative = (*level, entry.name)
        try:
            metadata = entry.stat(follow_symlinks=False)
            if _is_link(metadata):
                continue
            if entry.is_file(follow_symlinks=False):
                state.add_file(relative, metadata)
            elif recursive and entry.is_dir(follow_symlinks=False):
                state.dirs.add(relative)
                _stat_checked(entry.path, relative, recursive=True, top=top, state=state)
        except FileNotFoundError:
            continue


__all__ = [
    "DiskFile",
    "ScanResult",
    "scan",
    "digest",
    "ensure_root",
    "open_read",
    "read_bytes",
    "remove",
    "stat",
    "walk",
    "write_atomic",
]
