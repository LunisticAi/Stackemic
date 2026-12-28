"""testing_database_for builds the tables of the given models, whatever the working directory holds."""

from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy import Column, Integer, MetaData, String, Table, inspect
from stackemic.tooling.testing import testing_database_for

REVISION_OF_ANOTHER_TABLE = '''\
"""unrelated"""

revision = "other_0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    raise AssertionError("testing_database_for must not run the revisions of the working directory")


def downgrade() -> None:
    pass
'''


def _tables() -> list[Table]:
    metadata = MetaData()
    parents = Table("helper_parents", metadata, Column("id", Integer, primary_key=True))
    children = Table(
        "helper_children",
        metadata,
        Column("id", Integer, primary_key=True),
        Column("title", String(80), nullable=False),
    )
    return [parents, children]


def _table_names(tables: list[Table]) -> set[str]:
    engine = testing_database_for(tables).build().engine
    return set(inspect(engine).get_table_names())


def test_builds_the_model_tables_in_a_directory_without_a_project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)

    assert _table_names(_tables()) == {"helper_parents", "helper_children"}


def test_builds_the_model_tables_in_a_project_that_has_revisions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    versions = tmp_path / "migrations" / "versions"
    versions.mkdir(parents=True)
    (versions / "other_0001.py").write_text(REVISION_OF_ANOTHER_TABLE, encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    assert _table_names(_tables()) == {"helper_parents", "helper_children"}


def test_records_no_revision(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    versions = tmp_path / "migrations" / "versions"
    versions.mkdir(parents=True)
    (versions / "other_0001.py").write_text(REVISION_OF_ANOTHER_TABLE, encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    assert "alembic_version" not in _table_names(_tables())
