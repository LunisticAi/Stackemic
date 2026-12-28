from __future__ import annotations

import logging

from stackemic import BaseModel, Stack, Stackemic
from stackemic.adapters.starlette import StarletteAdapter as StarletteAdapter
from stackemic.tooling.testing.helpers import LifespanTestClient as TestClient
from stackemic.tooling.testing.helpers import testing_database_for


class Probe(Stack(BaseModel)):
    pass


class _FakeTelemetryInstrumentor:
    def __init__(self) -> None:
        self.codes: list[str] = []

    def record_internal_surface_failure(self, failure_code: str) -> None:
        self.codes.append(failure_code)


def test_artifact_decode_errors_remain_redacted_to_clients(monkeypatch, tmp_path) -> None:
    from stackemic.runtime.devtools import devtools_view_cache
    from stackemic.runtime.internal import artifact_surface

    cache_root = tmp_path / "cache"
    cache_root.mkdir(parents=True, exist_ok=True)
    (cache_root / "devtools_view.json").write_text("{ bad-json }", encoding="utf-8")
    monkeypatch.setattr(
        devtools_view_cache, "get_project_cache_dir_by_key", lambda _key: cache_root
    )
    monkeypatch.setattr(artifact_surface, "ensure_runtime_registration", lambda _request: True)

    app = Stackemic(
        "internal-surface-classification",
        stacks=[Probe],
        database=testing_database_for([Probe]),
        project_root=tmp_path,
        mode="dev",
        runtime_tools={
            "dev": {"health": True, "devtools": True, "loopback": True, "tokens": ("token",)}
        },
    )
    client = TestClient(app.app)
    response = client.get("/_stackemic/devtools/view", headers={"Authorization": "Bearer token"})
    assert response.status_code == 503
    assert response.json() == {
        "detail": {
            "error": "artifacts_unavailable",
            "code": "artifact_cache_invalid_json",
        }
    }


def test_internal_failure_classification_emits_structured_failure_code(
    monkeypatch, tmp_path, caplog
) -> None:
    from stackemic.runtime.devtools import devtools_view_cache
    from stackemic.runtime.internal import artifact_surface

    cache_root = tmp_path / "cache"
    cache_root.mkdir(parents=True, exist_ok=True)
    (cache_root / "devtools_view.json").write_text("{ bad-json }", encoding="utf-8")
    monkeypatch.setattr(
        devtools_view_cache, "get_project_cache_dir_by_key", lambda _key: cache_root
    )
    monkeypatch.setattr(artifact_surface, "ensure_runtime_registration", lambda _request: True)

    app = Stackemic(
        "internal-surface-classification-metrics",
        stacks=[Probe],
        database=testing_database_for([Probe]),
        project_root=tmp_path,
        mode="dev",
        runtime_tools={
            "dev": {"health": True, "devtools": True, "loopback": True, "tokens": ("token",)}
        },
    )
    fake = _FakeTelemetryInstrumentor()
    setattr(app, "_telemetry_instrumentor", fake)

    with caplog.at_level(logging.WARNING, logger="stackemic.runtime.internal.artifact_surface"):
        client = TestClient(app.app)
        client.get("/_stackemic/devtools/view", headers={"Authorization": "Bearer token"})

    assert "artifact_cache_invalid_json" in fake.codes
    record = next(
        record
        for record in caplog.records
        if getattr(record, "failure_code", "") == "artifact_cache_invalid_json"
    )
    assert record.phase == "internal_surface"
    assert record.failure_code == "artifact_cache_invalid_json"
