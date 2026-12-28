"""Workspaces whose code Stackemic tools may import or run."""

from __future__ import annotations

import json
import logging
import os
import tempfile
from pathlib import Path

from platformdirs import PlatformDirs

TRUST_FILE_NAME = "trusted-workspaces.json"

_APP_NAME = "stackemic"
_logger = logging.getLogger(__name__)


def trust_file() -> Path:
    """Return the user config file that lists trusted workspaces."""
    return Path(PlatformDirs(appname=_APP_NAME, appauthor=False).user_config_path) / TRUST_FILE_NAME


def _resolve(path: Path) -> Path:
    return Path(path).expanduser().resolve()


def _read_entries() -> tuple[str, ...]:
    """Return the stored entries; a missing or malformed file counts as empty."""
    file = trust_file()
    try:
        raw = file.read_text(encoding="utf-8")
    except FileNotFoundError:
        return ()
    except OSError as exc:
        _logger.warning("Ignoring unreadable trust file %s: %s", file, exc)
        return ()
    try:
        entries = json.loads(raw)
    except json.JSONDecodeError as exc:
        _logger.warning("Ignoring malformed trust file %s: %s", file, exc)
        return ()
    if not isinstance(entries, list) or not all(isinstance(entry, str) for entry in entries):
        _logger.warning("Ignoring malformed trust file %s: expected a list of paths", file)
        return ()
    return tuple(entries)


def _write_entries(entries: tuple[Path, ...]) -> None:
    """Replace the trust file atomically with mode 0600."""
    file = trust_file()
    file.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps([str(entry) for entry in entries], indent=2) + "\n"
    fd, tmp_name = tempfile.mkstemp(dir=file.parent, prefix=".trusted-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(payload)
        os.chmod(tmp_name, 0o600)
        os.replace(tmp_name, file)
    except BaseException:
        Path(tmp_name).unlink(missing_ok=True)
        raise


def trusted_paths() -> tuple[Path, ...]:
    """Return the resolved trusted paths; empty when the file is missing."""
    return tuple(dict.fromkeys(_resolve(Path(entry)) for entry in _read_entries()))


def is_trusted(path: Path) -> bool:
    """Return True when the resolved path equals or lies inside a trusted path."""
    target = _resolve(path)
    return any(target == root or root in target.parents for root in trusted_paths())


def trust(path: Path) -> None:
    """Add the resolved path to the trust file."""
    resolved = _resolve(path)
    current = trusted_paths()
    if resolved in current:
        return
    _write_entries((*current, resolved))


def untrust(path: Path) -> None:
    """Remove the resolved path from the trust file; a no-op when absent."""
    resolved = _resolve(path)
    current = trusted_paths()
    if resolved not in current:
        return
    _write_entries(tuple(root for root in current if root != resolved))
