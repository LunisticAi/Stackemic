"""Unit tests for public session/bootstrap export removals."""

from __future__ import annotations

import pytest


def test_databases_exports_sqlite() -> None:
    from stackemic.databases import SQLite

    assert SQLite is not None


@pytest.mark.parametrize(
    "import_path",
    [
        "from stackemic import sqlite_session_factory",
        "from stackemic import sqlalchemy_session_factory",
        "from stackemic." + "bootstrap import sqlite_session_factory",
        "from stackemic." + "bootstrap import sqlalchemy_session_factory",
    ],
)
def test_legacy_factory_imports_fail(import_path: str) -> None:
    with pytest.raises(ImportError):
        exec(import_path)
