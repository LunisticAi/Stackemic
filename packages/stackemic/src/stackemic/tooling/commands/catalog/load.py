from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, Optional, Tuple


def _read_json_optional(path: Optional[Path]) -> Tuple[Optional[Any], Optional[str]]:
    if not path:
        return None, None
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f), None
    except FileNotFoundError:
        return None, f"missing: {path}"
    except Exception as exc:
        return None, f"error reading {path}: {exc}"


def _read_text_optional(path: Optional[Path]) -> Tuple[Optional[str], Optional[str]]:
    if not path:
        return None, None
    try:
        with open(path, "r", encoding="utf-8") as f:
            return f.read(), None
    except FileNotFoundError:
        return None, f"missing: {path}"
    except Exception as exc:
        return None, f"error reading {path}: {exc}"


def _approval_history_path(root: Path) -> Path:
    return root / ".stackemic" / "approvals.json"


def _load_approval_history(root: Path) -> list[Dict[str, Any]]:
    path = _approval_history_path(root)
    if not path.exists():
        return []
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        return []
    if isinstance(data, list):
        return [entry for entry in data if isinstance(entry, dict)]
    return []


def _append_approval_history(
    root: Path,
    record: Dict[str, Any],
    limit: int = 20,
) -> None:
    path = _approval_history_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    history = _load_approval_history(root)
    history.append(record)
    if limit and len(history) > limit:
        history = history[-limit:]
    with open(path, "w", encoding="utf-8") as f:
        json.dump(history, f, indent=2)


def _resolve_object(spec: str, *, default_module: Optional[str] = None) -> Any:
    if ":" in spec:
        module_name, attr = spec.split(":", 1)
    elif "." in spec:
        module_name, attr = spec.rsplit(".", 1)
    else:
        if not default_module:
            raise SystemExit(
                f"Cannot resolve reference '{spec}'; provide module.Class or module:Class"
            )
        module_name = default_module
        attr = spec
    mod = __import__(module_name, fromlist=[attr])
    if not hasattr(mod, attr):
        raise SystemExit(
            f"Reference '{spec}' not found (module '{module_name}' missing attribute '{attr}')"
        )
    return getattr(mod, attr)
