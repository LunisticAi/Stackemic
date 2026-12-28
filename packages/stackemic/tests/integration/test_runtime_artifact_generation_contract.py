from __future__ import annotations

from pathlib import Path

from stackemic import GET, BaseModel, Stack, Stackemic
from stackemic.tooling.testing.helpers import LifespanTestClient as TestClient
from stackemic.tooling.testing.helpers import testing_database_for


class ArtifactContractItem(BaseModel):
    __tablename__ = "artifact_contract_items"
    __route__ = "artifact-contract-items"

    id: int

    @GET("")
    def list(self):
        return []


def test_runtime_artifacts_endpoint_emits_strict_contract() -> None:
    runtime = Stackemic(
        "artifact-contract",
        stacks=[Stack(ArtifactContractItem)],
        database=testing_database_for([ArtifactContractItem]),
        project_root=Path.cwd().resolve(),
        runtime_origin="http://127.0.0.1:8000",
        runtime_tools="dev",
    )

    with TestClient(runtime.app) as client:
        response = client.get("/_stackemic/artifacts")

    assert response.status_code == 200
    payload = response.json()
    assert payload["version"] == 3
    assert "endpoints" in payload
    assert "stacks" in payload
    assert "models" in payload
