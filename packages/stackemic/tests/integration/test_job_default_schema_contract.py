"""Framework job tables carry the numeric server defaults, new or adopted from a legacy layout."""

from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy import inspect
from stackemic import BaseModel, JobsConfig, SchemaManagementConfig, Stack, Stackemic, job
from stackemic.databases import SQLite
from stackemic.runtime.boot.schema_startup import initialize_managed_schema_if_needed


class _JobRecord(BaseModel):
    __tablename__ = "job_default_schema_records"


async def _deliver(self, name: str) -> None:
    del self, name


_JobStack = type("JobDefaultStack", (Stack(_JobRecord),), {"deliver": job(_deliver)})

_DEFAULTS = (
    ("_stackemic_jobs", "checkpoint_sequence"),
    ("_stackemic_job_attempts", "last_checkpoint_sequence"),
)


def _runtime(database_path: Path) -> Stackemic:
    return Stackemic(
        "job-default-schema",
        stacks=[_JobStack],
        database=SQLite(str(database_path)),
        jobs=JobsConfig(),
        mode="dev",
        schema_management=SchemaManagementConfig(mode="bootstrap"),
        project_root=database_path.parent,
    )


def _numeric_defaults(runtime: Stackemic) -> dict[tuple[str, str], str | None]:
    inspector = inspect(runtime.database_runtime.engine)
    return {
        (table, column): {
            entry["name"]: entry["default"] for entry in inspector.get_columns(table)
        }[column]
        for table, column in _DEFAULTS
    }


@pytest.mark.integration
def test_bootstrapped_job_tables_have_numeric_defaults(tmp_path: Path) -> None:
    runtime = _runtime(tmp_path / "jobs.sqlite3")
    try:
        initialize_managed_schema_if_needed(runtime)
        assert _numeric_defaults(runtime) == {key: "0" for key in _DEFAULTS}
    finally:
        runtime.database_runtime.engine.dispose()
