from pathlib import Path

import pytest
from stackemic import POST, BaseModel, Session, Stack, Stackemic
from stackemic.core.context.endpoint import get_current_endpoint_context
from stackemic.tooling.testing.helpers import LifespanTestClient as TestClient
from stackemic.tooling.testing.helpers import testing_database_for


class PrivateRecord(BaseModel):
    __tablename__ = "private_dispatch_records"

    def record(self, value: str) -> dict[str, object]:
        session = Session.require_bound()
        return {
            "value": value,
            "context": self,
            "current_context": get_current_endpoint_context(),
            "session_bound": self.session is session,
        }


class PrivateWorkflow(Stack(BaseModel)):
    @POST("execute")
    def execute(self, value: str) -> dict[str, object]:
        child = PrivateRecord.record(value=value)
        return {
            "value": child["value"],
            "same_context": child["context"] is self and child["current_context"] is self,
            "same_session": child["session_bound"],
        }


@pytest.mark.integration
def test_public_use_case_dispatches_private_method_in_same_managed_scope(
    tmp_path: Path,
) -> None:
    app = Stackemic(
        "private-method-dispatch-tests",
        stacks=[PrivateWorkflow, Stack(PrivateRecord)],
        database=testing_database_for([PrivateRecord]),
        project_root=tmp_path,
        policy_defaults={"auth": {"enabled": False}},
    )

    assert all(route.method_name != "record" for route in app.config.iter_routes())
    with TestClient(app.app):
        result = app.stack(PrivateWorkflow).execute(value="pending")

    assert result == {
        "value": "pending",
        "same_context": True,
        "same_session": True,
    }
