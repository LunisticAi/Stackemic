from __future__ import annotations

import json
import logging
import os
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional

from stackemic.paths.cache import cache_root, cache_root_candidates

LOGGER = logging.getLogger(__name__)


def _cache_root() -> Path:
    return cache_root()


def _slug_for_key(project_key: str) -> str:
    slug = re.sub(r"[^a-zA-Z0-9_-]+", "-", str(project_key)).strip("-")
    return slug[:80] or "project"


def get_project_cache_dir_by_key(project_key: str) -> Path:
    """Return and create a project cache directory for a write operation."""
    directory = _cache_root() / "projects" / _slug_for_key(project_key)
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def existing_project_cache_dir_by_key(project_key: str) -> Path | None:
    """Return an existing project cache directory without mutating disk."""
    relative = Path("projects") / _slug_for_key(project_key)
    for root in cache_root_candidates():
        candidate = root / relative
        try:
            if candidate.is_dir():
                return candidate
        except OSError:
            continue
    return None


def existing_project_cache_dirs() -> tuple[Path, ...]:
    """List readable project cache directories without mutating disk."""
    projects: list[Path] = []
    seen: set[Path] = set()
    for root in cache_root_candidates():
        projects_root = root / "projects"
        try:
            if not projects_root.is_dir():
                continue
            entries = tuple(projects_root.iterdir())
        except OSError:
            continue
        for entry in entries:
            try:
                if not entry.is_dir():
                    continue
                resolved = entry.resolve()
            except OSError:
                continue
            if resolved in seen:
                continue
            seen.add(resolved)
            projects.append(resolved)
    return tuple(sorted(projects, key=lambda path: path.as_posix()))


def _load_meta(meta_path: Path) -> Dict[str, Any]:
    try:
        if meta_path.exists():
            data = json.loads(meta_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
    except (OSError, json.JSONDecodeError):
        pass
    return {
        "artifacts": {},
    }


def _ensure_meta_defaults(
    meta: Dict[str, Any],
    *,
    source: str,
    project_key: str,
    project_root: Optional[Path],
) -> Dict[str, Any]:
    payload = dict(meta)
    payload.setdefault("artifacts", {})
    payload["source"] = source
    payload["project_key"] = project_key
    if project_root is not None:
        try:
            payload["project_root"] = str(Path(project_root).expanduser().resolve())
        except Exception:
            payload["project_root"] = str(project_root)
    return payload


def _write_meta(meta_path: Path, payload: Dict[str, Any]) -> None:
    _atomic_write_text(meta_path, json.dumps(payload, indent=2, sort_keys=True))


def _atomic_write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{path.name}.",
        suffix=".tmp",
        dir=path.parent,
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
        os.replace(tmp_path, path)
    finally:
        try:
            tmp_path.unlink()
        except FileNotFoundError:
            pass
        except Exception:
            LOGGER.debug("failed to remove temporary cache file", exc_info=True)


def _atomic_write_bytes(path: Path, content: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{path.name}.",
        suffix=".tmp",
        dir=path.parent,
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(content)
        os.replace(tmp_path, path)
    finally:
        try:
            tmp_path.unlink()
        except FileNotFoundError:
            pass
        except Exception:
            LOGGER.debug("failed to remove temporary cache file", exc_info=True)


def _write_artifact_entry(
    *,
    base: Path,
    meta: Dict[str, Any],
    name: str,
    entry: Dict[str, Any],
) -> None:
    payload = dict(meta)
    payload.setdefault("artifacts", {})[name] = entry
    payload["updated_at"] = datetime.now(timezone.utc).isoformat()
    _write_meta(base / "meta.json", payload)


def load_project_meta_by_key(
    project_key: str,
    *,
    source: str = "runtime",
    project_root: Optional[Path] = None,
) -> Dict[str, Any]:
    project_dir = existing_project_cache_dir_by_key(project_key)
    meta = _load_meta(project_dir / "meta.json") if project_dir is not None else {"artifacts": {}}
    return _ensure_meta_defaults(
        meta,
        source=source,
        project_key=project_key,
        project_root=project_root,
    )


def cache_project_json_by_key(
    project_key: str,
    name: str,
    payload: Dict[str, Any],
    *,
    source: str = "runtime",
    project_root: Optional[Path] = None,
    source_path: Optional[Path] = None,
    summary: Optional[Dict[str, Any]] = None,
) -> Path:
    base = get_project_cache_dir_by_key(project_key)
    path = base / f"{name}.json"
    _atomic_write_text(path, json.dumps(payload, indent=2, sort_keys=True))
    meta = load_project_meta_by_key(project_key, source=source, project_root=project_root)
    entry: Dict[str, Any] = {
        "path": str(path),
        "written_at": datetime.now(timezone.utc).isoformat(),
        "type": "json",
    }
    if source_path is not None:
        try:
            entry["source_path"] = str(Path(source_path).resolve())
        except Exception:
            entry["source_path"] = str(source_path)
    if summary is not None:
        entry["summary"] = summary
    _write_artifact_entry(base=base, meta=meta, name=name, entry=entry)
    return path


def cache_project_text_by_key(
    project_key: str,
    name: str,
    content: str,
    *,
    source: str = "runtime",
    project_root: Optional[Path] = None,
    source_path: Optional[Path] = None,
) -> Path:
    base = get_project_cache_dir_by_key(project_key)
    path = base / f"{name}.txt"
    _atomic_write_text(path, content)
    meta = load_project_meta_by_key(project_key, source=source, project_root=project_root)
    entry: Dict[str, Any] = {
        "path": str(path),
        "written_at": datetime.now(timezone.utc).isoformat(),
        "type": "text",
    }
    if source_path is not None:
        entry["source_path"] = str(Path(source_path).resolve())
    _write_artifact_entry(base=base, meta=meta, name=name, entry=entry)
    return path


def cache_project_file_by_key(
    project_key: str,
    name: str,
    source: Path,
    *,
    cache_source: str = "runtime",
    project_root: Optional[Path] = None,
) -> Path:
    base = get_project_cache_dir_by_key(project_key)
    src = Path(source).expanduser().resolve()
    dest = base / (name + src.suffix)
    try:
        data = src.read_bytes()
        _atomic_write_bytes(dest, data)
    except Exception:
        _atomic_write_text(dest, str(src))
    meta = load_project_meta_by_key(project_key, source=cache_source, project_root=project_root)
    entry = {
        "path": str(dest),
        "written_at": datetime.now(timezone.utc).isoformat(),
        "source_path": str(src),
        "type": "file",
    }
    _write_artifact_entry(base=base, meta=meta, name=name, entry=entry)
    return dest


__all__ = [
    "get_project_cache_dir_by_key",
    "existing_project_cache_dir_by_key",
    "existing_project_cache_dirs",
    "load_project_meta_by_key",
    "cache_project_json_by_key",
    "cache_project_text_by_key",
    "cache_project_file_by_key",
]
