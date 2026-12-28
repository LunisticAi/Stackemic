"""Sync command handler for Stackemic runtime artifacts."""

from __future__ import annotations

import os
from argparse import Namespace

from stackemic import sync

from .app_lifecycle import LifecycleContext
from .run_loader import load_app_object

_LIFECYCLE_ATTRS = (
    "mode",
    "project_root",
    "workspace_path",
    "database_path",
    "cache_dir",
    "service_home",
    "runtime_origin",
)


def _build_lifecycle_context(args: Namespace) -> LifecycleContext | None:
    kwargs = {}
    for key in _LIFECYCLE_ATTRS:
        val = getattr(args, key, None)
        if val is not None:
            kwargs[key] = val
    return LifecycleContext(**kwargs) if kwargs else None


def handle_sync(args: Namespace) -> int:
    if getattr(args, "cache_dir", None):
        os.environ["STACKEMIC_CACHE_DIR"] = str(args.cache_dir)
    try:
        app_obj = load_app_object(args.app_ref, context=_build_lifecycle_context(args))
        result = sync(app_obj)
    except Exception as exc:
        print(f"Error: {exc}")
        return 1
    print(f"synced {result['project_key']} -> {result['artifacts']}")
    return 0


__all__ = ["handle_sync"]
