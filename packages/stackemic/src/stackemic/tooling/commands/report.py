"""Runtime report and stats command handlers."""

from __future__ import annotations

import json
from typing import Any

from ...adapters.sdk.runtime_tools import detect_runtime_mode


def handle_stats(args: Any) -> int:
    if args.stats_cmd != "mapper":
        return 1
    try:
        from ...core.models.orm import mapper_registry

        stats = {
            "registry_mappers": len(list(mapper_registry.mappers)),
            "registry_tables": len(mapper_registry.metadata.tables),
        }
    except Exception as exc:
        raise SystemExit(f"stats mapper: cannot access runtime stats: {exc}") from exc
    print(json.dumps(stats, indent=2))
    return 0


def handle_report(_: Any) -> int:
    try:
        from ...core.models.orm import mapper_registry

        mapper_stats = {
            "registry_mappers": len(list(mapper_registry.mappers)),
            "registry_tables": len(mapper_registry.metadata.tables),
        }
    except Exception:
        mapper_stats = {}

    data = {
        "mode": detect_runtime_mode(),
        "mapper_stats": mapper_stats,
    }
    print(json.dumps(data, indent=2))
    return 0
