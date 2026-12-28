"""Keep managed application records outside uv's tool-environment directory."""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any


def _move_path(raw: str, previous: Path, current: Path) -> str:
    if not isinstance(raw, str):
        raise ValueError("Managed application record has an invalid snapshot path.")
    path = Path(raw)
    if not path.is_absolute() or ".." in path.parts:
        raise ValueError("Managed application record has an unsafe snapshot path.")
    if path.is_relative_to(current):
        return raw
    if not path.is_relative_to(previous):
        raise ValueError("Managed application record points outside its state directory.")
    return str(current / path.relative_to(previous))


def relocate_record(
    record: dict[str, Any],
    tool_dir: Path,
    current: Path,
) -> dict[str, Any]:
    """Relocate snapshot paths without changing artifact contents or hashes."""
    previous = tool_dir / ".stackemic-apps"
    result = dict(record)
    result["wheel"] = _move_path(record["wheel"], previous, current)
    wheels = record.get("local_wheels", [])
    hashes = record.get("local_wheel_hashes", {})
    if not isinstance(wheels, list) or not isinstance(hashes, dict):
        raise ValueError("Managed application record has invalid local wheel metadata.")
    result["local_wheels"] = [_move_path(item, previous, current) for item in wheels]
    result["local_wheel_hashes"] = {
        _move_path(item, previous, current): digest for item, digest in hashes.items()
    }
    if record.get("locked_requirements") is not None:
        result["locked_requirements"] = _move_path(record["locked_requirements"], previous, current)
    return result


def write_record(path: Path, record: dict[str, Any]) -> None:
    """Atomically replace a validated record; retain it if a write is interrupted."""
    pending = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=".stackemic-move-",
            delete=False,
        ) as output:
            pending = Path(output.name)
            json.dump(record, output, sort_keys=True)
        os.replace(pending, path)
    finally:
        if pending is not None:
            pending.unlink(missing_ok=True)


def state_root(tool_dir: Path) -> Path:
    """Move the directory once; records are repaired on their next validated read."""
    previous = tool_dir / ".stackemic-apps"
    current = tool_dir.parent / f".{tool_dir.name}-stackemic-apps"
    if previous.is_symlink() or current.is_symlink():
        raise ValueError("Managed uv-tool metadata path is unsafe.")
    if current.exists() and not current.is_dir():
        raise ValueError("Managed uv-tool metadata path is not a directory.")
    if previous.exists():
        if not previous.is_dir() or current.exists():
            raise ValueError("Managed uv-tool metadata directories conflict.")
        for item in previous.rglob("*"):
            if item.is_symlink():
                raise ValueError("Managed uv-tool metadata contains a symbolic link.")
        os.rename(previous, current)
    return current
