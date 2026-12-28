from __future__ import annotations

from pathlib import Path


def test_export_package_has_no_legacy_payload_builders_dependency() -> None:
    root = Path(__file__).resolve().parents[4]
    export_dir = (
        root / "packages/stackemic/src/stackemic/runtime/codegen/artifacts/client_generation/export"
    )
    legacy_file = export_dir / "_legacy_payload_builders.py"

    assert not legacy_file.exists()

    for py_file in export_dir.glob("*.py"):
        contents = py_file.read_text(encoding="utf-8")
        assert "_legacy_payload_builders" not in contents
