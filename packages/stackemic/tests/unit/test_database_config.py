"""Tests for database-adapter runtime validation and construction."""

from __future__ import annotations

from pathlib import Path

import pytest
from stackemic.databases import DatabaseContext, SQLite
from stackemic.runtime.boot.config.database import build_database


def _context() -> DatabaseContext:
    return DatabaseContext(app_name="tests", mode="test", project_root=Path.cwd())


def test_build_database_requires_database_adapter() -> None:
    with pytest.raises(
        TypeError,
        match=r'database is required. Pass database=SQLite\("app.db"\).',
    ):
        build_database(None, context=_context())


def test_build_database_rejects_non_adapter_values() -> None:
    with pytest.raises(
        TypeError,
        match="database must implement the Stackemic DatabaseAdapter protocol",
    ):
        build_database("not_a_database", context=_context())  # type: ignore[arg-type]


def test_build_database_rejects_invalid_build_result() -> None:
    class BadAdapter:
        name = "sqlite"

        def build(self, ctx=None):
            return object()

        def close(self):
            return None

        def resolve_capabilities(self):
            return None

        def check_readiness(self):
            return None

        def classify_error(self, error):
            return None

    with pytest.raises(
        TypeError,
        match=r"DatabaseAdapter.build\(\) must return DatabaseBuildResult",
    ):
        build_database(BadAdapter(), context=_context())  # type: ignore[arg-type]


def test_build_database_accepts_sqlite_adapter() -> None:
    runtime = build_database(SQLite(), context=_context())

    assert runtime.backend_name == "sqlite"
    assert runtime.context == _context()
