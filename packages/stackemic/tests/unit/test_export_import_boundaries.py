"""Import-boundary regression tests for export/CLI layers."""

from __future__ import annotations

from pathlib import Path

PACKAGE_ROOT = Path(__file__).resolve().parents[2]
COMMANDS_INIT_PATH = PACKAGE_ROOT / "src" / "stackemic" / "tooling" / "commands" / "__init__.py"
CATALOG_INIT_PATH = (
    PACKAGE_ROOT / "src" / "stackemic" / "tooling" / "commands" / "catalog" / "__init__.py"
)


def test_commands_package_init_has_no_eager_import_fanout() -> None:
    source = COMMANDS_INIT_PATH.read_text(encoding="utf-8")
    assert "from . import" not in source


def test_catalog_package_exports_without_artifacts_dependency() -> None:
    source = CATALOG_INIT_PATH.read_text(encoding="utf-8")
    assert "tooling.commands.catalog.artifacts" not in source
    assert "artifacts" not in source
