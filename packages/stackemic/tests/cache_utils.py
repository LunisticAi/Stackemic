"""Test helpers for working with Stackemic cache directories."""

from __future__ import annotations

import os
from pathlib import Path


def projects_cache_dir() -> Path:
    """Return the projects cache directory honoring STACKEMIC_CACHE_DIR."""
    override = os.getenv("STACKEMIC_CACHE_DIR")
    if override:
        root = Path(override).expanduser().resolve()
    else:  # pragma: no cover - fallback for local runs without env
        try:
            from platformdirs import user_cache_dir

            root = Path(user_cache_dir("stackemic"))
        except Exception:
            root = Path.home() / ".cache" / "stackemic"
    projects = root / "projects"
    projects.mkdir(parents=True, exist_ok=True)
    return projects
