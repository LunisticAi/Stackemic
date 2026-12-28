from __future__ import annotations

import pytest
from stackemic import POST, BaseModel, Session, Stack
from stackemic.tooling.testing.helpers import LifespanTestClient as TestClient
from stackemic.tooling.testing.helpers import testing_database_for

from ._helpers import make_public_app

pytestmark = pytest.mark.integration


class _UnsupportedResponseValue:
    __slots__ = ()


class SerializationMutation(Stack(BaseModel)):
    __tablename__ = "serialization_mutations"

    name: str

    @POST("")
    def create(self, name) -> dict[str, str]:
        Session.add(SerializationMutation(name=name))
        return {"value": _UnsupportedResponseValue()}


def test_mutation_rolls_back_when_adapter_cannot_prepare_response() -> None:
    database = testing_database_for([SerializationMutation])
    app = make_public_app(
        "response-transaction-boundary",
        stacks=[SerializationMutation],
        database=database,
    )
    route = next(spec for spec in app.config.routes if spec.method_name == "create")

    with TestClient(app.app, raise_server_exceptions=False) as client:
        response = client.post(route.path, json={"name": "must-rollback"})

        assert response.status_code == 500
        with database.build().session_local() as session:
            assert session.query(SerializationMutation).count() == 0
