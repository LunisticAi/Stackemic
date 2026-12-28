"""Fail-closed filesystem identity and access-control proofs."""

from __future__ import annotations

import os
import re
import stat
import subprocess
import sys
from pathlib import Path
from typing import Iterable

_DARWIN_LS = Path("/bin/ls")
_DARWIN_ACL_ENTRY = re.compile(r"^\s+\d+:\s")
_POSIX_ACL_XATTRS = frozenset(
    {
        "system.posix_acl_access",
        "system.posix_acl_default",
    }
)


def _effective_uid() -> int | None:
    get_effective_uid = getattr(os, "geteuid", None)
    return int(get_effective_uid()) if callable(get_effective_uid) else None


def _trusted_executable(path: Path) -> bool:
    try:
        path_stat = os.lstat(path)
    except OSError:
        return False
    return (
        stat.S_ISREG(path_stat.st_mode)
        and path_stat.st_uid == 0
        and stat.S_IMODE(path_stat.st_mode) & 0o022 == 0
        and os.access(path, os.X_OK)
    )


def require_acl_free(path: Path) -> None:
    """Prove that a real path has no extended access-control entries."""

    if os.name == "nt":  # pragma: no cover - production mutation is POSIX-only
        return
    if sys.platform == "darwin":
        if not _trusted_executable(_DARWIN_LS):
            raise OSError("trusted ACL inspection utility is unavailable")
        try:
            inspected = subprocess.run(
                [str(_DARWIN_LS), "-lde", str(path)],
                capture_output=True,
                check=False,
                text=True,
                timeout=5,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise OSError("ACL inspection failed") from exc
        lines = inspected.stdout.splitlines()
        if inspected.returncode != 0 or not lines or not lines[0].split():
            raise OSError("ACL inspection was inconclusive")
        if lines[0].split()[0].endswith("+") or any(
            _DARWIN_ACL_ENTRY.match(line) for line in lines[1:]
        ):
            raise OSError("extended ACL entries are not supported")
        return
    if sys.platform.startswith("linux"):
        listxattr = getattr(os, "listxattr", None)
        if not callable(listxattr):
            raise OSError("POSIX ACL inspection is unavailable")
        try:
            attributes = set(listxattr(path, follow_symlinks=False))
        except OSError as exc:
            raise OSError("POSIX ACL inspection failed") from exc
        if attributes & _POSIX_ACL_XATTRS:
            raise OSError("extended ACL entries are not supported")
        return
    raise OSError(f"ACL inspection is unsupported on '{sys.platform}'")


def _require_owner(path_stat: os.stat_result) -> None:
    effective_uid = _effective_uid()
    if effective_uid is not None and path_stat.st_uid != effective_uid:
        raise OSError("path is not owned by the effective user")


def validate_owner_controlled_directory(path: Path) -> os.stat_result:
    path_stat = os.lstat(path)
    if stat.S_ISLNK(path_stat.st_mode) or not stat.S_ISDIR(path_stat.st_mode):
        raise OSError("path is not a real directory")
    if os.name != "nt":
        _require_owner(path_stat)
        if stat.S_IMODE(path_stat.st_mode) & 0o022:
            raise OSError("directory is group- or world-writable")
    require_acl_free(path)
    return path_stat


def validate_private_directory(
    path: Path,
    *,
    allowed_modes: Iterable[int] = (0o700,),
) -> os.stat_result:
    path_stat = validate_owner_controlled_directory(path)
    if os.name != "nt" and stat.S_IMODE(path_stat.st_mode) not in set(allowed_modes):
        raise OSError("private directory mode is not permitted")
    return path_stat


def validate_private_file(
    path: Path,
    *,
    allowed_modes: Iterable[int] = (0o600,),
    descriptor: int | None = None,
) -> os.stat_result:
    path_stat = os.lstat(path)
    if stat.S_ISLNK(path_stat.st_mode) or not stat.S_ISREG(path_stat.st_mode):
        raise OSError("path is not a regular non-symlink file")
    if path_stat.st_nlink != 1:
        raise OSError("private file has aliases")
    if os.name != "nt":
        _require_owner(path_stat)
        if stat.S_IMODE(path_stat.st_mode) not in set(allowed_modes):
            raise OSError("private file mode is not permitted")
    if descriptor is not None:
        descriptor_stat = os.fstat(descriptor)
        if (
            not stat.S_ISREG(descriptor_stat.st_mode)
            or descriptor_stat.st_nlink != 1
            or (descriptor_stat.st_dev, descriptor_stat.st_ino)
            != (path_stat.st_dev, path_stat.st_ino)
        ):
            raise OSError("private file descriptor identity changed")
    require_acl_free(path)
    return path_stat


__all__ = [
    "require_acl_free",
    "validate_owner_controlled_directory",
    "validate_private_directory",
    "validate_private_file",
]
