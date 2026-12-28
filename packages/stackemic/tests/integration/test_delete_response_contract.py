"""The artifact of a DELETE route states what the runtime sends."""

from __future__ import annotations

from typing import Any

import pytest
from stackemic import DELETE, BaseModel, Stack, Stackemic
from stackemic.runtime.codegen.artifacts.client_generation.export.openapi_build import (
    _success_status,
)
from stackemic.tooling.testing.helpers import testing_database_for
from starlette.testclient import TestClient


class Removal(Stack(BaseModel)):
    __tablename__ = "delete_contract_removals"

    @DELETE("model", auth=False)
    def with_model(self) -> dict[str, int]:
        return {"removed": 1}

    @DELETE("empty-model", auth=False)
    def with_empty_model(self) -> list[int]:
        return []

    @DELETE("nothing", auth=False)
    def with_nothing(self) -> None:
        return None


def _api() -> Stackemic:
    return Stackemic(
        "delete-contract",
        stacks=[Removal],
        prefix="/api",
        database=testing_database_for([Removal]),
    )


@pytest.mark.parametrize(
    "path,method,body",
    [
        ("model", "with_model", {"removed": 1}),
        ("empty-model", "with_empty_model", []),
        ("nothing", "with_nothing", None),
    ],
)
def test_artifact_status_matches_the_response(path: str, method: str, body: Any) -> None:
    api = _api()
    route = next(item for item in api.config.routes if item.method_name == method)

    with TestClient(api.app, raise_server_exceptions=False) as client:
        response = client.delete(f"/api/delete_contract_removals/{path}")

    assert str(response.status_code) == _success_status(route)
    if body is None:
        assert response.content == b""
    else:
        assert response.json() == body
