from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict

from stackemic.runtime.codegen.catalog.cache import _atomic_write_text

from ..artifacts_contract import (
    GENERATION_METADATA_KEYS,
    assert_strict_artifact_v3,
    compute_artifact_etag,
)


def write_json(path: Path, payload: Any) -> None:
    content = json.dumps(payload, indent=2, sort_keys=True)
    try:
        if path.read_text(encoding="utf-8") == content:
            return
    except (FileNotFoundError, OSError):
        pass
    _atomic_write_text(path, content)


def _existing_generation_time(
    artifact_path: Path,
    semantic_payload: Dict[str, Any],
) -> str | None:
    try:
        existing = json.loads(artifact_path.read_text(encoding="utf-8"))
    except (FileNotFoundError, OSError, ValueError, TypeError):
        return None
    if not isinstance(existing, dict):
        return None
    existing_semantic = {
        key: value for key, value in existing.items() if key not in GENERATION_METADATA_KEYS
    }
    generated_at = existing.get("generated_at")
    if existing_semantic == semantic_payload and isinstance(generated_at, str):
        return generated_at
    return None


def write_projected_artifact(path: Path, semantic: Dict[str, Any]) -> None:
    """Write one projected client artifact; an equal artifact leaves the file untouched."""
    path.parent.mkdir(parents=True, exist_ok=True)
    generated_at = _existing_generation_time(path, semantic)
    artifact = {
        **semantic,
        "generated_at": generated_at or datetime.now(timezone.utc).isoformat(),
    }
    artifact["etag"] = compute_artifact_etag(artifact)
    write_json(path, artifact)


def write_client_artifacts(
    *,
    output_dir: Path,
    strict_endpoints: Dict[str, Dict[str, Any]],
    stacks: Dict[str, Dict[str, Any]],
    export_aliases: Dict[str, str],
    model_catalog: Dict[str, Any],
    schemas: Dict[str, Any],
    application: Dict[str, str],
    applications: Dict[str, Any],
    base_url: str,
    options: Any,
    openapi: Dict[str, Any] | None,
    router: Dict[str, Any] | None,
    client_surfaces: Dict[str, Any] | None = None,
    peer_routes: Dict[str, Any] | None = None,
) -> Dict[str, Any]:
    semantic_artifacts = {
        "version": 3,
        "application": application,
        "applications": applications,
        "base_url": base_url,
        "endpoints": strict_endpoints,
        "stacks": stacks,
        "exports": export_aliases,
        "models": model_catalog,
        "schemas": schemas,
    }
    if client_surfaces is not None:
        semantic_artifacts["client_surfaces"] = client_surfaces
    if peer_routes is not None:
        semantic_artifacts["peer_routes"] = peer_routes
    artifact_path = output_dir / "stackemic.artifacts.json"
    generated_at = _existing_generation_time(artifact_path, semantic_artifacts)
    artifacts = {
        **semantic_artifacts,
        "generated_at": generated_at or datetime.now(timezone.utc).isoformat(),
    }
    artifacts["etag"] = compute_artifact_etag(artifacts)

    if options.strict:
        assert_strict_artifact_v3(artifacts)
    write_json(artifact_path, artifacts)
    write_json(output_dir / "stackemic.models.json", model_catalog)

    if options.emit_openapi_json and openapi is not None:
        write_json(output_dir / "stackemic.openapi.json", openapi)
    if options.emit_router_json and router is not None:
        write_json(output_dir / "stackemic.router.json", router)

    summary = {
        "artifacts": str(artifact_path),
        "endpoint_count": len(strict_endpoints),
        "stack_count": len(stacks),
        "models": len(model_catalog),
        "base_url": base_url,
        "output_dir": str(output_dir),
        "emit_openapi_json": options.emit_openapi_json,
        "emit_router_json": options.emit_router_json,
    }
    return summary
