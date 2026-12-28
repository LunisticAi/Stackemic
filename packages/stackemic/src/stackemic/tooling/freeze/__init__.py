from __future__ import annotations

import json
import os
from functools import lru_cache
from typing import Any, Dict, List, Optional, Type, cast


@lru_cache(maxsize=1)
def _load_freeze_cached(path: str) -> Dict[str, Any]:
    with open(path, "r", encoding="utf-8") as f:
        return cast(Dict[str, Any], json.load(f))


def load_freeze(path: Optional[str] = None) -> Dict[str, Any]:
    """Load the freeze artifact defined by STACKEMIC_FREEZE_PATH (or explicit path)."""
    if path is None:
        path = os.getenv("STACKEMIC_FREEZE_PATH")
        if not path:
            raise RuntimeError("Freeze artifact path is required")
    return _load_freeze_cached(path)


def model_entry_for(model_class: Type, freeze: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    name = getattr(model_class, "__name__", None)
    if not name:
        return None
    for m in freeze.get("models", []) or []:
        if m.get("name") == name:
            return cast(Dict[str, Any], m)
    return None


def required_columns_from_entry(entry: Dict[str, Any]) -> List[str]:
    cols = []
    for f in entry.get("fields", []) or []:
        n = f.get("name")
        if n:
            cols.append(n)
    # Ensure 'id' is always present
    if "id" not in cols:
        cols.insert(0, "id")
    return cols
