"""Race-safe reads for small credential-bearing files."""

from __future__ import annotations

import os
import stat
import tempfile
from pathlib import Path


def read_private_file(
    path: Path,
    *,
    max_bytes: int,
    subject: str,
) -> bytes:
    """Read an owned regular file that is inaccessible to group and other users."""

    candidate = path.expanduser()
    try:
        initial_info = candidate.lstat()
    except OSError as exc:
        raise RuntimeError(f"Unable to read the {subject} file.") from exc
    if stat.S_ISLNK(initial_info.st_mode):
        raise RuntimeError(f"The {subject} file must not be a symbolic link.")
    if not stat.S_ISREG(initial_info.st_mode):
        raise RuntimeError(f"The {subject} file must be a regular file.")

    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0)
    flags |= getattr(os, "O_NOFOLLOW", 0)
    try:
        descriptor = os.open(candidate, flags)
    except OSError as exc:
        raise RuntimeError(f"Unable to read the {subject} file.") from exc
    try:
        info = os.fstat(descriptor)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_dev != initial_info.st_dev
            or info.st_ino != initial_info.st_ino
        ):
            raise RuntimeError(f"The {subject} file changed while it was opened.")
        if hasattr(os, "getuid") and info.st_uid != os.getuid():
            raise RuntimeError(f"The {subject} file must be owned by this user.")
        if os.name != "nt" and info.st_mode & 0o077:
            raise RuntimeError(
                f"The {subject} file must not be accessible by group or other users."
            )
        with os.fdopen(descriptor, "rb") as handle:
            descriptor = -1
            payload = handle.read(max_bytes + 1)
    finally:
        if descriptor >= 0:
            os.close(descriptor)

    if len(payload) > max_bytes:
        raise RuntimeError(f"The {subject} file is too large.")
    return payload


def write_private_text(path: Path, text: str) -> None:
    """Replace ``path`` in one step with a file that only its owner can read."""

    path = Path(path)
    descriptor, temp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_name, path)
    except BaseException:
        Path(temp_name).unlink(missing_ok=True)
        raise


__all__ = ["read_private_file", "write_private_text"]
