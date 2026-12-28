"""Retained production databases: a frozen database, and the converted project that upgrades it."""

from __future__ import annotations

import base64
import gzip
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

FIXTURE_ROOT = Path(__file__).resolve().parents[1] / "fixtures" / "migrations"


@dataclass(frozen=True)
class RetainedMigrationCase:
    fixture_id: str
    database_base64_path: Path
    database_sha256: str
    project_root: Path
    source_revision: str
    head_revision: str
    expected_rows: Mapping[str, list[Mapping[str, Any]]]
    provenance: Mapping[str, Any]


def retained_migration_cases() -> tuple[RetainedMigrationCase, ...]:
    cases: list[RetainedMigrationCase] = []
    for manifest_path in sorted((FIXTURE_ROOT / "retained").glob("*/manifest.json")):
        payload = json.loads(manifest_path.read_text(encoding="utf-8"))
        cases.append(
            RetainedMigrationCase(
                fixture_id=str(payload["fixture_id"]),
                database_base64_path=manifest_path.parent / payload["database_base64"],
                database_sha256=str(payload["database_sha256"]),
                project_root=(manifest_path.parent / payload["project_path"]).resolve(),
                source_revision=str(payload["source_revision"]),
                head_revision=str(payload["head_revision"]),
                expected_rows=payload["expected_rows"],
                provenance=dict(payload.get("provenance") or {}),
            )
        )
    return tuple(cases)


def decoded_fixture_bytes(case: RetainedMigrationCase) -> bytes:
    payload = base64.b64decode(case.database_base64_path.read_text(encoding="utf-8"))
    if case.database_base64_path.name.endswith(".gz.b64"):
        return gzip.decompress(payload)
    return payload


def copy_retained_database(case: RetainedMigrationCase, target_directory: Path) -> Path:
    target = target_directory / f"{case.fixture_id}.sqlite3"
    target.write_bytes(decoded_fixture_bytes(case))
    return target
