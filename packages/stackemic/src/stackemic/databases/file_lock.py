"""Low-level, cross-platform exclusive file locking for database lifecycles."""

from __future__ import annotations

import os
import stat
import time
from contextlib import contextmanager
from importlib import import_module
from pathlib import Path
from typing import Any, Iterator, Literal

from .file_security import validate_private_directory, validate_private_file

_WINDOWS_LOCK_OFFSET = (1 << 31) - 1


class ExclusiveFileLockError(RuntimeError):
    """Report a stable reason without coupling callers to one lifecycle."""

    def __init__(self, reason: Literal["invalid", "locked"], message: str) -> None:
        super().__init__(message)
        self.reason = reason


def _try_lock(descriptor: int) -> bool:
    if os.name == "nt":  # pragma: no cover - exercised on Windows CI
        msvcrt: Any = import_module("msvcrt")
        os.lseek(descriptor, _WINDOWS_LOCK_OFFSET, os.SEEK_SET)
        try:
            msvcrt.locking(descriptor, msvcrt.LK_NBLCK, 1)
        except OSError:
            return False
        return True

    import fcntl

    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return False
    return True


def _unlock(descriptor: int) -> None:
    if os.name == "nt":  # pragma: no cover - exercised on Windows CI
        msvcrt: Any = import_module("msvcrt")
        os.lseek(descriptor, _WINDOWS_LOCK_OFFSET, os.SEEK_SET)
        msvcrt.locking(descriptor, msvcrt.LK_UNLCK, 1)
        return

    import fcntl

    fcntl.flock(descriptor, fcntl.LOCK_UN)


def _fsync_directory(path: Path) -> None:
    if not hasattr(os, "O_DIRECTORY"):
        return
    descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _prepare_private_directory(path: Path) -> None:
    try:
        created = False
        try:
            path.mkdir(mode=0o700, parents=True, exist_ok=False)
            created = True
        except FileExistsError:
            pass
        if created and os.name != "nt":
            os.chmod(path, 0o700)
        validate_private_directory(path)
    except OSError as exc:
        raise ExclusiveFileLockError(
            "invalid",
            f"Lock directory '{path}' could not be prepared safely.",
        ) from exc


def _open_lock_file(path: Path) -> int:
    """Open a regular, private, non-symlink lock file and return its descriptor."""

    _prepare_private_directory(path.parent)
    try:
        flags = os.O_CREAT | os.O_RDWR
        flags |= getattr(os, "O_CLOEXEC", 0)
        flags |= getattr(os, "O_NOFOLLOW", 0)
        descriptor = os.open(path, flags, 0o600)
    except OSError as exc:
        raise ExclusiveFileLockError(
            "invalid",
            f"Lock file '{path}' could not be opened safely.",
        ) from exc

    try:
        try:
            lock_stat = os.fstat(descriptor)
        except OSError as exc:
            raise ExclusiveFileLockError(
                "invalid",
                f"Lock file '{path}' could not be inspected safely.",
            ) from exc
        if not stat.S_ISREG(lock_stat.st_mode):
            raise ExclusiveFileLockError(
                "invalid",
                f"Lock file '{path}' is not a regular file.",
            )
        if lock_stat.st_nlink != 1:
            raise ExclusiveFileLockError(
                "invalid",
                f"Lock file '{path}' has aliases and cannot be mutated safely.",
            )
        if os.name != "nt" and stat.S_IMODE(lock_stat.st_mode) != 0o600:
            raise ExclusiveFileLockError(
                "invalid",
                f"Lock file '{path}' must have mode 0600.",
            )
        try:
            validate_private_file(path, descriptor=descriptor)
        except OSError as exc:
            raise ExclusiveFileLockError(
                "invalid",
                f"Lock file '{path}' has unsafe ownership or access controls.",
            ) from exc
    except BaseException:
        os.close(descriptor)
        raise
    return descriptor


def exclusive_file_lock_is_held(path: Path) -> bool:
    """Report whether another holder owns the lock, without writing to it.

    The probe takes and drops the lock at once. It never writes or syncs the
    lock file, so a contender that waits for the lock is not delayed by disk
    latency and the owner payload stays intact.
    """

    descriptor = _open_lock_file(path)
    try:
        if not _try_lock(descriptor):
            return True
        _unlock(descriptor)
        return False
    finally:
        os.close(descriptor)


@contextmanager
def exclusive_file_lock(
    path: Path,
    *,
    payload: bytes,
    timeout: float,
) -> Iterator[Path]:
    """Hold a regular, non-symlink lock file until the context exits."""

    descriptor = _open_lock_file(path)
    acquired = False
    try:
        deadline = time.monotonic() + max(0.0, timeout)
        while not acquired:
            acquired = _try_lock(descriptor)
            if not acquired:
                if time.monotonic() >= deadline:
                    raise ExclusiveFileLockError(
                        "locked",
                        f"Another executor holds '{path}'.",
                    )
                time.sleep(min(0.05, max(0.0, deadline - time.monotonic())))

        os.ftruncate(descriptor, 0)
        os.lseek(descriptor, 0, os.SEEK_SET)
        os.write(descriptor, payload)
        os.fsync(descriptor)
        try:
            validate_private_file(path, descriptor=descriptor)
        except OSError as exc:
            raise ExclusiveFileLockError(
                "invalid",
                f"Lock file '{path}' changed while held.",
            ) from exc
        _fsync_directory(path.parent)
        yield path
    finally:
        try:
            if acquired:
                _unlock(descriptor)
        finally:
            os.close(descriptor)


__all__ = ["ExclusiveFileLockError", "exclusive_file_lock", "exclusive_file_lock_is_held"]
