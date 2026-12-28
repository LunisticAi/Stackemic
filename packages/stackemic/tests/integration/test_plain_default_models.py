from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
from alembic.autogenerate import produce_migrations
from alembic.runtime.migration import MigrationContext
from stackemic import (
    GET,
    POST,
    BaseModel,
    Session,
    Stack,
    Stackemic,
)
from stackemic.databases import SQLite
from stackemic.databases.migrations import (
    migration_connection,
    prepare_database,
)
from stackemic.databases.migrations.components import include_application_object
from stackemic.runtime.services.schema_management.target import migration_target
from stackemic.tooling.testing.helpers import LifespanTestClient

pytestmark = pytest.mark.integration


class VerifiedDefaultRecord(BaseModel):
    __tablename__ = "verified_plain_records"

    name: str
    flag: bool = False
    label: str = ""


class VerifiedDefaultStack(Stack(VerifiedDefaultRecord)):
    @GET
    def count(self) -> int:
        return Session.query(VerifiedDefaultRecord).count()


# Shape of the model in docs/user/06-capabilities/05-durable-jobs.md.
class DocumentedRuns(Stack(BaseModel)):
    __tablename__ = "documented_runs"
    run_id: str
    output: str = ""

    @POST
    def start(self, run_id):
        Session.add(DocumentedRuns(run_id=run_id))
        return {"run_id": run_id}

    @GET
    def output_of(self, run_id: str) -> dict[str, Any]:
        run = Session.query(DocumentedRuns).filter_by(run_id=run_id).one()
        return {"output": run.output}


# Shape of the model in docs/user/06-capabilities/17-singletons-and-leases.md.
class DocumentedRollup(BaseModel):
    __tablename__ = "documented_rollups"

    title: str = ""


class DocumentedRollupStack(Stack(DocumentedRollup)):
    @POST
    def record(self) -> dict[str, Any]:
        rollup = DocumentedRollup()
        Session.add(rollup)
        Session.flush()
        return {"title": rollup.title}


def _dev_runtime(tmp_path: Path, *stacks: type) -> Stackemic:
    api = Stackemic(
        "plain-default-models",
        stacks=list(stacks),
        database=SQLite(str(tmp_path / "plain-default-models.db")),
        mode="dev",
        project_root=tmp_path,
        policy_defaults={"auth": {"enabled": False, "required": False}},
    )
    return api


def test_plain_defaults_leave_ddl_unchanged_and_the_database_current(tmp_path: Path) -> None:
    database_path = tmp_path / "production.db"
    app = Stackemic(
        "plain-default-models",
        stacks=[VerifiedDefaultStack],
        database=SQLite(str(database_path)),
        mode="dev",
        project_root=tmp_path,
        policy_defaults={"auth": {"enabled": False, "required": False}},
    )
    with migration_connection(app.database_runtime.engine) as connection:
        prepare_database(migration_target(app), connection, app=app)
    with closing(sqlite3.connect(database_path)) as connection:
        (ddl,) = connection.execute(
            "SELECT sql FROM sqlite_master WHERE name = 'verified_plain_records'"
        ).fetchone()

    assert "DEFAULT" not in ddl.upper()
    with migration_connection(app.database_runtime.engine) as connection:
        context = MigrationContext.configure(
            connection,
            opts={"compare_type": True, "include_object": include_application_object},
        )
        assert produce_migrations(context, migration_target(app).metadata).upgrade_ops.is_empty()


def test_documented_durable_jobs_model_inserts_without_output(tmp_path: Path) -> None:
    api = _dev_runtime(tmp_path, DocumentedRuns)

    with LifespanTestClient(api.app) as client:
        started = client.post("/documented_runs/start", json={"run_id": "r1"})
        assert started.status_code == 201, started.text
        read = client.get("/documented_runs/output_of", params={"run_id": "r1"})

    assert read.status_code == 200, read.text
    assert read.json() == {"output": ""}


def test_documented_singleton_model_inserts_without_title(tmp_path: Path) -> None:
    api = _dev_runtime(tmp_path, DocumentedRollupStack)

    with LifespanTestClient(api.app) as client:
        recorded = client.post("/documented_rollups/record", json={})

    assert recorded.status_code == 201, recorded.text
    assert recorded.json() == {"title": ""}
