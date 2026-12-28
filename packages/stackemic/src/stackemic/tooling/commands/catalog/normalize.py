from __future__ import annotations

import json
from typing import Any, Dict


def _normalize_json_payload(data: Any) -> Any:
    try:
        return json.loads(json.dumps(data, sort_keys=True))
    except Exception:
        return data


def _normalize_router_payload(data: Dict[str, Any]) -> Dict[str, Any]:
    clone = _normalize_json_payload(data)
    if isinstance(clone, dict) and "generated_at" in clone:
        clone = dict(clone)
        clone["generated_at"] = "__STAMP__"
    return dict(clone) if isinstance(clone, dict) else {}
