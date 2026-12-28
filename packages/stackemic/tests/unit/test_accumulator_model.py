from __future__ import annotations

import pytest
from stackemic import AccumulatorModel, Session, Stack, Stackemic
from stackemic.databases import SQLite
from stackemic.runtime.services.sessions.leases import (
    close_sync_session_lease,
    open_sync_session_lease,
)


def test_accumulator_model_maps_inherited_default_fields():
    class WorkflowAccumulator(AccumulatorModel):
        __tablename__ = "workflow_accumulators"
        project_root: str

    table = WorkflowAccumulator.__table__

    assert "id" in table.c
    assert "created_at" in table.c
    assert "updated_at" in table.c
    assert "key" in table.c
    assert "payload_json" in table.c
    assert "version" in table.c
    assert "project_root" in table.c


def test_accumulator_payload_helpers_replace_patch_and_bump_version():
    class PayloadAccumulator(AccumulatorModel):
        __tablename__ = "payload_accumulators"

    row = PayloadAccumulator(key="project-a")

    assert row.payload() == {}
    row.replace_payload({"runtime": {"step": "SOURCE_SELECTION"}})
    assert row.payload() == {"runtime": {"step": "SOURCE_SELECTION"}}
    assert row.version == 1

    row.patch_payload({"active": True})
    assert row.payload() == {"runtime": {"step": "SOURCE_SELECTION"}, "active": True}
    assert row.version == 2
    assert not hasattr(row, "merge_payload")


def test_accumulator_model_methods_are_row_instance_implementation():
    class RunState(AccumulatorModel):
        __tablename__ = "run_state_accumulators"

        def start(self) -> dict:
            self.replace_payload({"step": "started"})
            self.patch_payload({"seen_files": 2})
            return self.payload()

    row = RunState(key="run-1")

    assert row.start() == {"step": "started", "seen_files": 2}
    assert row.version == 2


def test_accumulator_payload_helpers_reject_non_object_payloads():
    class StrictAccumulator(AccumulatorModel):
        __tablename__ = "strict_accumulators"

    row = StrictAccumulator(key="project-a")

    with pytest.raises(ValueError, match="payload_json must contain a JSON object"):
        row.payload_json = "[]"
        row.payload()

    with pytest.raises(TypeError, match="payload must be a JSON object"):
        row.replace_payload(["not", "object"])

    with pytest.raises(TypeError, match="payload must be a JSON object"):
        row.patch_payload(["not", "object"])


def test_accumulator_model_persists_through_stackemic_session(tmp_path):
    from stackemic.tooling.testing.helpers import LifespanTestClient

    class PersistedAccumulator(AccumulatorModel):
        __tablename__ = "persisted_accumulators"
        project_root: str

    app = Stackemic(
        "accumulator-test",
        stacks=[Stack(PersistedAccumulator)],
        database=SQLite(str(tmp_path / "accumulators.db")),
        project_root=tmp_path,
        mode="dev",
        schema_management={"mode": "bootstrap"},
        policy_defaults={"auth": {"enabled": False}},
        auth_policy=lambda spec, request, config: None,
    )

    row = PersistedAccumulator(key="workflow", project_root="/tmp/project")
    row.replace_payload({"step": "SOURCE_SELECTION"})
    row.patch_payload({"active": True})

    with LifespanTestClient(app.app):
        lease = open_sync_session_lease(app.session_factory)
        try:
            with Session.use(lease.db):
                Session.add(row)
                Session.commit()

                loaded = Session.query(PersistedAccumulator).filter_by(key="workflow").first()
        finally:
            close_sync_session_lease(lease)

    assert loaded is not None
    assert loaded.payload() == {"active": True, "step": "SOURCE_SELECTION"}
    assert loaded.version == 2
