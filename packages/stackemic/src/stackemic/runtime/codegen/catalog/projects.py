from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Union

from stackemic.paths.cache import cache_root_candidates

from ..artifacts.client_generation.artifacts_contract import assert_strict_artifact_v3

LOGGER = logging.getLogger(__name__)


@dataclass
class CachedProject:
    """Lightweight description of a cached Stackemic project."""

    directory: str
    meta: Dict[str, Any]


def _projects_dir() -> Path:
    return cache_root_candidates()[0] / "projects"


def _load_json(path: Path) -> Optional[Dict[str, Any]]:
    if not path.exists():
        return None
    try:
        with path.open("r", encoding="utf-8") as handle:
            data = json.load(handle)
        if isinstance(data, dict):
            return data
    except Exception:
        LOGGER.debug("Failed reading %s", path, exc_info=True)
    return None


def listProjects() -> List[CachedProject]:
    """
    Return cached Stackemic projects discovered on disk.

    Mirrors the public API exposed by the JavaScript client so tests can
    reason about cache selection without launching Node.
    """
    projects: List[CachedProject] = []
    seen: set[Path] = set()
    for cache_root in cache_root_candidates():
        root = cache_root / "projects"
        if not root.is_dir():
            continue
        for entry in sorted(root.iterdir()):
            resolved = entry.resolve()
            if not entry.is_dir() or resolved in seen:
                continue
            seen.add(resolved)
            meta = _load_json(entry / "meta.json") or {}
            projects.append(CachedProject(directory=str(entry), meta=meta))
    return projects


def loadArtifacts(project: Union[CachedProject, str, Path]) -> Optional[Dict[str, Any]]:
    """
    Load cached artifacts for a project.

    Returns a strict V3 artifacts payload or None when artifacts are missing
    or malformed.
    """
    target = project.directory if isinstance(project, CachedProject) else project
    directory = Path(target).expanduser().resolve()
    artifacts_path = directory / "stackemic.artifacts.json"
    payload = _load_json(artifacts_path)
    if not isinstance(payload, dict):
        return None
    try:
        assert_strict_artifact_v3(payload)
    except ValueError:
        return None
    return payload


def _parse_timestamp(value: Optional[str]) -> Optional[datetime]:
    if not value:
        return None
    for fmt in ("%Y-%m-%dT%H:%M:%S.%fZ", "%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%dT%H:%M:%S%z"):
        try:
            return (
                datetime.fromisoformat(value.replace("Z", "+00:00"))
                if fmt.endswith("%z")
                else datetime.strptime(value, fmt)
            )
        except Exception:
            continue
    try:
        return datetime.fromisoformat(value)
    except Exception:
        return None
