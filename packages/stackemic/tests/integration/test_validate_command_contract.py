from __future__ import annotations

import json

import pytest
from stackemic import BaseModel, Stack, Stackemic
from stackemic.databases import SQLite
from stackemic.databases.migrations import migration_connection, prepare_database
from stackemic.runtime.services.schema_management.target import migration_target
from stackemic.schema import CheckConstraint, Column, String, UniqueConstraint
from stackemic.tooling.commands.validate import _validate_db_against_freeze
from stackemic.tooling.freeze.spec import build_freeze_spec


def _initialize_file_database(app: Stackemic) -> None:
    """Write the first revision of a file-backed app and upgrade its database."""
    with migration_connection(app.database_runtime.engine) as connection:
        prepare_database(migration_target(app), connection, app=app)


@pytest.mark.integration
def test_validate_db_against_freeze_accepts_real_sqlite_schema(tmp_path) -> None:
    class Widget(BaseModel):
        __tablename__ = "validate_widgets"
        slug: str = Column(String(255), nullable=False)
        count: int | None
        __constraints__ = [
            UniqueConstraint("slug", name="uq_validate_widgets_slug"),
            CheckConstraint("count >= 0", name="ck_validate_widgets_count"),
        ]

    db_path = tmp_path / "validate.sqlite3"
    app = Stackemic(
        "validate-widgets",
        project_root=tmp_path,
        stacks=[Stack(Widget)],
        database=SQLite(str(db_path)),
    )
    _initialize_file_database(app)
    runtime = app.database_runtime

    freeze_path = tmp_path / "freeze.json"
    freeze_path.write_text(json.dumps(build_freeze_spec([Widget])), encoding="utf-8")

    _validate_db_against_freeze(runtime.db_url, str(freeze_path), strict=True)


@pytest.mark.integration
def test_validate_db_against_freeze_rejects_real_sqlite_default_mismatch(tmp_path) -> None:
    class Report(BaseModel):
        __tablename__ = "validate_reports"
        title: str
        age: int | None

    db_path = tmp_path / "validate-defaults.sqlite3"
    app = Stackemic(
        "validate-reports",
        project_root=tmp_path,
        stacks=[Stack(Report)],
        database=SQLite(str(db_path)),
    )
    _initialize_file_database(app)
    runtime = app.database_runtime

    freeze = build_freeze_spec([Report])
    report_entry = next(model for model in freeze["models"] if model["table"] == "validate_reports")
    age_field = next(field for field in report_entry["fields"] if field["name"] == "age")
    age_field["has_default"] = True
    age_field["default"] = "18"

    freeze_path = tmp_path / "freeze.json"
    freeze_path.write_text(json.dumps(freeze), encoding="utf-8")

    with pytest.raises(SystemExit) as exc:
        _validate_db_against_freeze(runtime.db_url, str(freeze_path), strict=True)
    assert exc.value.code == 2
