from __future__ import annotations

from stackemic import GET, BaseModel, Stack, Stackemic
from stackemic.adapters.starlette import StarletteAdapter as StarletteAdapter
from stackemic.tooling.testing.helpers import LifespanTestClient as TestClient
from stackemic.tooling.testing.helpers import testing_database_for


class ArtifactsErrorProbe(Stack(BaseModel)):
    @GET("ping")
    def ping(self):
        return {"ok": True}


def test_artifacts_endpoint_maps_export_contract_refresh_failure(monkeypatch) -> None:
    from stackemic.adapters.sdk.internal_surface import InternalSurfaceResponse
    from stackemic.runtime.internal.adapter_surfaces import RuntimeInternalSurfaceService

    monkeypatch.setattr(
        RuntimeInternalSurfaceService,
        "artifacts",
        lambda _self, _request: InternalSurfaceResponse(
            {"error": "artifacts_unavailable", "code": "export_contract_failed"},
            status=503,
        ),
    )

    app = Stackemic(
        "artifacts-export-error",
        stacks=[ArtifactsErrorProbe],
        database=testing_database_for([ArtifactsErrorProbe]),
        runtime_tools="dev",
    )

    client = TestClient(app.app)
    response = client.get("/_stackemic/artifacts")

    assert response.status_code == 503
    body = response.json()
    assert "detail" in body, body
    assert "error" in body["detail"], body
    assert body["detail"]["error"] == "artifacts_unavailable"
    assert body["detail"]["code"] == "export_contract_failed", body


def test_artifacts_endpoint_maps_runtime_refresh_failure_code(monkeypatch, caplog) -> None:
    import logging

    from stackemic.runtime.internal import artifact_surface
    from stackemic.runtime.internal import devtools as runtime_tools_devtools

    def _explode(_instance):
        raise ValueError("refresh exploded")

    monkeypatch.setattr(runtime_tools_devtools, "refresh_runtime_artifacts", _explode)
    monkeypatch.setattr(artifact_surface, "ensure_runtime_registration", lambda _request: True)

    app = Stackemic(
        "artifacts-runtime-refresh-error",
        stacks=[ArtifactsErrorProbe],
        database=testing_database_for([ArtifactsErrorProbe]),
        runtime_tools="dev",
    )

    with caplog.at_level(logging.ERROR, logger="stackemic.runtime.internal.artifact_surface"):
        client = TestClient(app.app)
        response = client.get("/_stackemic/artifacts?fresh=1")

    assert response.status_code == 503
    body = response.json()
    assert body["detail"]["error"] == "artifacts_unavailable"
    assert body["detail"]["code"] == "runtime_artifact_refresh_failed"
    record = next(
        record
        for record in caplog.records
        if getattr(record, "event", "") == "stackemic.request.error"
    )
    assert record.failure_code == "runtime_artifact_refresh_failed"
