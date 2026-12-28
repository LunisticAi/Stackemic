"""Shared cache directory resolution for core and runtime catalog code."""

from __future__ import annotations

import os
import tempfile
from pathlib import Path
from typing import Optional

try:
    from platformdirs import user_cache_dir
except Exception:  # pragma: no cover - fallback when package missing at runtime
    user_cache_dir = None  # type: ignore

_APP_NAME = "stackemic"


def _normalize_candidate(candidate: Path) -> Path:
    root = candidate.expanduser()
    try:
        return root.resolve()
    except Exception:
        return root.absolute()


def _default_cache_root_candidates() -> tuple[Path, ...]:
    candidates: list[Path] = []
    if user_cache_dir is not None:
        candidates.append(Path(user_cache_dir(_APP_NAME, appauthor=False)))
    candidates.extend(
        (
            Path.home() / ".cache" / _APP_NAME,
            Path(tempfile.gettempdir()) / _APP_NAME,
        )
    )
    return tuple(dict.fromkeys(_normalize_candidate(candidate) for candidate in candidates))


def cache_root_candidates() -> tuple[Path, ...]:
    """Return cache locations without creating or probing them."""
    override = os.getenv("STACKEMIC_CACHE_DIR")
    if override:
        return (_normalize_candidate(Path(override)),)
    return _default_cache_root_candidates()


def runtime_registry_root() -> Path:
    """Return the per-user folder of live runtime registrations.

    Every runtime of the user registers here, so DevTools, the Vite runtime proxy, and
    runtime control find it. ``STACKEMIC_CACHE_DIR`` moves project artifacts only;
    ``STACKEMIC_RUNTIME_REGISTRY_DIR`` moves this folder.
    """
    override = os.getenv("STACKEMIC_RUNTIME_REGISTRY_DIR")
    if override:
        return _normalize_candidate(Path(override))
    return _default_cache_root_candidates()[0] / "runtimes"


def cache_root() -> Path:
    """Return a writable cache root, creating it for a write operation."""

    def _try_root(candidate: Path) -> Optional[Path]:
        try:
            root = _normalize_candidate(candidate)
            root.mkdir(parents=True, exist_ok=True)
            return root
        except Exception:
            return None

    for candidate in cache_root_candidates():
        root = _try_root(candidate)
        if root is not None:
            return root

    return Path(tempfile.gettempdir()) / _APP_NAME


__all__ = ["cache_root", "cache_root_candidates", "runtime_registry_root"]
