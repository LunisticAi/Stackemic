from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class SchemaContext:
    application: str | None
    project_key: str | None
    project_root: Path | None
    db_url: str | None
    artifacts_etag: str | None


def _normalize_project_key(project_key: str | None) -> str | None:
    value = str(project_key or "").strip()
    return value or None


def _normalize_application(application: str | None) -> str | None:
    value = str(application or "").strip()
    return value or None


def _normalize_db_url(db_url: str | None) -> str | None:
    value = str(db_url or "").strip()
    return value or None


def _resolve_path(path_like: Any) -> Path | None:
    if path_like is None:
        return None
    try:
        return Path(path_like).expanduser().resolve()
    except (OSError, ValueError, TypeError):
        return None


def _latest_runtime_record_for_key(project_key: str) -> dict[str, Any] | None:
    from stackemic.runtime.codegen.catalog.runtime_registry import iter_runtime_instances

    latest: dict[str, Any] | None = None
    latest_seen = ""
    for record in iter_runtime_instances():
        if not isinstance(record, dict):
            continue
        if str(record.get("project_key") or "").strip() != project_key:
            continue
        seen = str(record.get("last_seen_at") or record.get("registered_at") or "").strip()
        if latest is None or seen >= latest_seen:
            latest = record
            latest_seen = seen
    return latest


def _artifacts_etag_from_cache(project_key: str) -> str | None:
    from stackemic.runtime.codegen.catalog.cache import get_project_cache_dir_by_key

    path = get_project_cache_dir_by_key(project_key) / "stackemic.artifacts.json"
    if not path.exists():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return None
    if not isinstance(payload, dict):
        return None
    etag = str(payload.get("etag") or "").strip()
    return etag or None


def resolve_schema_context(instance: Any) -> SchemaContext:
    application = _normalize_application(getattr(instance, "name", None))
    project_key = _normalize_project_key(getattr(instance, "project_key", None))
    project_root = _resolve_path(getattr(instance, "project_root", None))
    db_url = _normalize_db_url(
        getattr(instance, "database_url", None)
        or getattr(getattr(instance, "session_factory", None), "db_url", None)
    )
    artifacts_etag: str | None = None
    if project_key:
        record = _latest_runtime_record_for_key(project_key)
        if isinstance(record, dict):
            artifacts_etag = _normalize_db_url(record.get("artifacts_etag"))
        if artifacts_etag is None:
            artifacts_etag = _artifacts_etag_from_cache(project_key)
    return SchemaContext(
        application=application,
        project_key=project_key,
        project_root=project_root,
        db_url=db_url,
        artifacts_etag=artifacts_etag,
    )
