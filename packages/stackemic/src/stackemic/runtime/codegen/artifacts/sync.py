from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from stackemic.runtime.internal.devtools import _refresh_runtime_cache

from ..catalog.cache import get_project_cache_dir_by_key


def sync(instance: Any) -> dict[str, Any]:
    if os.getenv("STACKEMIC_RUNTIME_CACHE_DISABLE", "").strip() == "1":
        raise RuntimeError("Stackemic sync is disabled by STACKEMIC_RUNTIME_CACHE_DISABLE=1.")
    if not hasattr(instance, "_stacks") or not hasattr(instance, "config"):
        raise TypeError("stackemic.sync(...) expects a configured Stackemic instance.")

    from stackemic.runtime.application_service.client_surface_exports import (
        ensure_client_surface_exports,
    )

    ensure_client_surface_exports(instance)
    _refresh_runtime_cache(instance)

    runtime_ref = getattr(instance, "runtime_project_ref", None)
    project_key = str(getattr(runtime_ref, "key", "") or "")
    if not project_key:
        raise RuntimeError("Stackemic sync could not resolve a project key.")
    cache_dir = get_project_cache_dir_by_key(project_key)
    artifacts_path = cache_dir / "stackemic.artifacts.json"
    if not artifacts_path.exists():
        raise RuntimeError(f"Stackemic sync did not write artifacts for project '{project_key}'.")
    index = json.loads((cache_dir / "clients.json").read_text(encoding="utf-8"))
    return {
        "project_key": project_key,
        "project_root": str(Path(getattr(runtime_ref, "project_root", "")).resolve()),
        "cache_dir": str(cache_dir),
        "artifacts": str(artifacts_path),
        "clients": {name: str(cache_dir / relative) for name, relative in index["clients"].items()},
    }


__all__ = ["sync"]
