"""The migration package exists, Alembic is a runtime dependency, and the names are consistent."""

from __future__ import annotations

from pathlib import Path

import alembic
from packaging.version import Version
from stackemic.databases import migrations
from stackemic.databases.migrations import (
    FRAMEWORK_VERSION_LOCATION,
    RESERVED_TABLE_PREFIX,
    VERSION_TABLE,
    MigrationError,
)

PACKAGE_PYPROJECT = Path(__file__).resolve().parents[2] / "pyproject.toml"


def test_alembic_is_a_runtime_dependency() -> None:
    assert Version(alembic.__version__) >= Version("1.19")
    assert '"alembic>=1.20.1,<2"' in PACKAGE_PYPROJECT.read_text(encoding="utf-8")


def test_one_version_table_and_one_framework_location() -> None:
    assert VERSION_TABLE == "alembic_version"
    assert FRAMEWORK_VERSION_LOCATION == "stackemic.databases.migrations:framework"
    assert RESERVED_TABLE_PREFIX == "_stackemic_"


def test_the_package_does_not_export_per_component_names() -> None:
    for name in (
        "FRAMEWORK_VERSION_TABLE",
        "APPLICATION_VERSION_TABLE",
        "MODEL_SCHEMA_TABLE",
        "COMPONENT_ORDER",
        "JOBS_COMPONENT",
        "MESH_COMPONENT",
        "HOTSWAP_COMPONENT",
        "APPLICATION_SCOPE",
        "child_version_table",
    ):
        assert not hasattr(migrations, name)


def test_migration_error_round_trips() -> None:
    error = MigrationError("x", "y", details={"a": 1})
    assert error.to_dict() == {"code": "x", "details": {"a": 1}, "message": "y"}
