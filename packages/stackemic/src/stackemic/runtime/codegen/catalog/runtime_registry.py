from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, Optional
from urllib.parse import urlparse

from stackemic.paths.cache import runtime_registry_root

from .cache import _atomic_write_text, get_project_cache_dir_by_key

LOGGER = logging.getLogger(__name__)


def build_runtime_instance_id(project_key: str, pid: int) -> str:
    return f"{project_key}:{pid}"


def validate_loopback_origin(origin: str) -> str | None:
    parsed = urlparse(origin)
    if parsed.scheme != "http":
        return None
    if parsed.path not in ("", "/") or parsed.query or parsed.fragment:
        return None
    if not parsed.hostname or parsed.port is None:
        return None

    host = parsed.hostname.lower()
    if host not in {"127.0.0.1", "localhost", "::1"}:
        return None

    host_repr = f"[{host}]" if ":" in host else host
    return f"{parsed.scheme}://{host_repr}:{parsed.port}"


def _runtime_path(instance_id: str) -> Path:
    filename = sha256(instance_id.encode("utf-8")).hexdigest()
    return runtime_registry_root() / f"{filename}.json"


def _read_record(path: Path) -> Optional[Dict[str, Any]]:
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return data
    except Exception:
        LOGGER.debug("failed to read runtime record", exc_info=True)
    return None


def _write_record(path: Path, payload: Dict[str, Any]) -> None:
    _atomic_write_text(path, json.dumps(payload, indent=2, sort_keys=True))


def _read_cached_artifact_signal(project_key: str) -> tuple[str | None, str | None]:
    # Registration can occur after the first artifact refresh. Seed the signal
    # from the same validated view that HTTP serves when a runtime view exists.
    if (get_project_cache_dir_by_key(project_key) / "devtools_view.json").exists():
        from stackemic.runtime.devtools.devtools_view_cache import (
            compute_devtools_etag,
            load_cached_devtools_view,
        )

        view, _error = load_cached_devtools_view(project_key)
        if view is None:
            return None, None
        return compute_devtools_etag(view), view.get("generated_at")
    artifacts_path = get_project_cache_dir_by_key(project_key) / "stackemic.artifacts.json"
    if not artifacts_path.exists():
        return None, None
    try:
        payload = json.loads(artifacts_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return None, None
    if not isinstance(payload, dict):
        return None, None
    etag = payload.get("etag")
    generated_at = payload.get("generated_at")
    return (
        str(etag).strip() if isinstance(etag, str) and etag.strip() else None,
        str(generated_at).strip()
        if isinstance(generated_at, str) and generated_at.strip()
        else None,
    )


def register_runtime_instance(
    *,
    project_key: str,
    app_name: str,
    project_root: str,
    origin: str,
    pid: int,
    db_url: str | None = None,
) -> Path:
    instance_id = build_runtime_instance_id(project_key, pid)
    normalized_origin = validate_loopback_origin(origin)
    if normalized_origin is None:
        raise ValueError("origin must be http loopback with port")

    now = datetime.now(timezone.utc).isoformat()
    path = _runtime_path(instance_id)
    existing = _read_record(path)
    cached_artifacts_etag, cached_artifacts_updated_at = _read_cached_artifact_signal(project_key)
    normalized_db_url = str(db_url or "").strip() or None
    record = dict(
        version=1,
        instance_id=instance_id,
        project_key=project_key,
        app_name=app_name,
        project_root=project_root,
        cache_dir=str(get_project_cache_dir_by_key(project_key)),
        origin=normalized_origin,
        pid=pid,
        registered_at=now,
        last_seen_at=now,
        artifacts_etag=(
            existing.get("artifacts_etag")
            if isinstance(existing, dict) and existing.get("artifacts_etag")
            else cached_artifacts_etag
        ),
        artifacts_updated_at=(
            existing.get("artifacts_updated_at")
            if isinstance(existing, dict) and existing.get("artifacts_updated_at")
            else cached_artifacts_updated_at
        ),
        db_url=(
            normalized_db_url
            if normalized_db_url is not None
            else (
                str(existing.get("db_url") or "").strip() or None
                if isinstance(existing, dict)
                else None
            )
        ),
    )
    _write_record(path, record)
    return path


def load_runtime_instance(project_key: str, instance_id: str) -> dict[str, Any] | None:
    return _read_record(_runtime_path(instance_id))


def set_runtime_artifact_signal(
    *,
    project_key: str,
    pid: int,
    artifacts_etag: str | None,
    artifacts_updated_at: str | None = None,
) -> dict[str, Any] | None:
    instance_id = build_runtime_instance_id(project_key, pid)
    path = _runtime_path(instance_id)
    record = _read_record(path)
    if record is None or not isinstance(record, dict):
        return None

    normalized_etag = str(artifacts_etag or "").strip() or None
    normalized_updated_at = (
        str(artifacts_updated_at or "").strip() or datetime.now(timezone.utc).isoformat()
    )
    record["artifacts_etag"] = normalized_etag
    record["artifacts_updated_at"] = normalized_updated_at
    _write_record(path, record)
    return record


def touch_runtime_instance(
    *, project_key: str, instance_id: str, pid: int
) -> dict[str, Any] | None:
    path = _runtime_path(instance_id)
    record = _read_record(path)
    if not isinstance(record, dict):
        return None
    if record.get("project_key") != project_key or record.get("instance_id") != instance_id:
        return None
    if int(record.get("pid", -1)) != int(pid):
        return None
    record["last_seen_at"] = datetime.now(timezone.utc).isoformat()
    _write_record(path, record)
    return record


def delete_runtime_instance(project_key: str, instance_id: str) -> None:
    path = _runtime_path(instance_id)
    try:
        path.unlink()
    except FileNotFoundError:
        return
    except Exception:
        LOGGER.debug("failed to delete runtime record", exc_info=True)


def iter_runtime_instances() -> Iterator[dict[str, Any]]:
    registry = runtime_registry_root()
    if not registry.is_dir():
        return iter(())

    def _iter() -> Iterator[dict[str, Any]]:
        for runtime_path in sorted(registry.glob("*.json"), key=lambda p: p.name):
            record = _read_record(runtime_path)
            if isinstance(record, dict):
                yield record

    return _iter()


def delete_dead_runtime_instances(project_key: str, *, is_alive: Callable[[int], bool]) -> None:
    """Delete the records that stopped processes of one project left behind.

    A process deletes its own record when it stops, so only a crash leaves one. The age of
    a record says nothing: an idle runtime does not update it.
    """
    for record in list(iter_runtime_instances()):
        pid = record.get("pid")
        if record.get("project_key") == project_key and isinstance(pid, int) and not is_alive(pid):
            delete_runtime_instance(project_key, str(record.get("instance_id") or ""))
