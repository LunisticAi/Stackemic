from __future__ import annotations

import json
from pathlib import Path

from stackemic.runtime.codegen.catalog.projects import loadArtifacts


def _write(path: Path, payload: dict) -> None:
    path.write_text(json.dumps(payload), encoding="utf-8")


def test_load_artifacts_reads_strict_v3_payload(tmp_path: Path):
    _write(
        tmp_path / "stackemic.artifacts.json",
        {
            "version": 3,
            "generated_at": "2026-01-01T00:00:00Z",
            "application": {"id": "test-app", "root": str(tmp_path)},
            "applications": {},
            "base_url": "/api",
            "endpoints": {},
            "stacks": {},
            "exports": {},
            "models": {},
            "schemas": {},
        },
    )

    payload = loadArtifacts(tmp_path)
    assert payload is not None
    assert payload["version"] == 3


def test_load_artifacts_rejects_strict_v2_payload(tmp_path: Path):
    _write(
        tmp_path / "stackemic.artifacts.json",
        {
            "version": 2,
            "generated_at": "2026-01-01T00:00:00Z",
            "application": {"id": "test-app", "root": str(tmp_path)},
            "applications": {},
            "base_url": "/api",
            "endpoints": {},
            "stacks": {},
            "exports": {},
            "models": {},
            "schemas": {},
        },
    )

    assert loadArtifacts(tmp_path) is None


def test_load_artifacts_does_not_reconstruct_from_split_files(tmp_path: Path):
    _write(tmp_path / "openapi.json", {"paths": {}})
    _write(tmp_path / "router.json", {"primary": {"methods": {}}})
    _write(tmp_path / "stackemic.models.json", {"demo:Item": {"name": "Item"}})

    assert loadArtifacts(tmp_path) is None


def test_load_artifacts_rejects_malformed_v3_payload(tmp_path: Path):
    _write(
        tmp_path / "stackemic.artifacts.json",
        {
            "version": 3,
            "generated_at": "2026-01-01T00:00:00Z",
            "base_url": "/api",
            "endpoints": {},
            "stacks": {},
            "exports": {},
            "models": {},
            # missing schemas
        },
    )

    assert loadArtifacts(tmp_path) is None


def test_load_artifacts_rejects_wrong_required_dict_type(tmp_path: Path):
    _write(
        tmp_path / "stackemic.artifacts.json",
        {
            "version": 3,
            "generated_at": "2026-01-01T00:00:00Z",
            "base_url": "/api",
            "endpoints": [],
            "stacks": {},
            "exports": {},
            "models": {},
            "schemas": {},
        },
    )

    assert loadArtifacts(tmp_path) is None
