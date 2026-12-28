from __future__ import annotations

import logging

import anyio
from stackemic import BaseModel, Stack, Stackemic
from stackemic.adapters.starlette import StarletteAdapter as StarletteAdapter
from stackemic.runtime.internal import health as runtime_health
from stackemic.runtime.services import schema_management as schema_management_module
from stackemic.tooling.testing.helpers import LifespanTestClient as TestClient
from stackemic.tooling.testing.helpers import testing_database_for


class Probe(Stack(BaseModel)):
    pass


def _app(
    readiness_timeout_seconds: float = 0.25, project_key: str = "readiness-backend"
) -> Stackemic:
    return Stackemic(
        project_key,
        stacks=[Probe],
        database=testing_database_for([Probe]),
        readiness_timeout_seconds=readiness_timeout_seconds,
        mode="dev",
        runtime_tools={"dev": {"health": True, "devtools": False, "loopback": True}},
    )


def _expected_remediation(app: Stackemic):
    """Build the remediation the readiness path builds for the same application."""

    return schema_management_module.build_schema_management_remediation(
        project_root=app.project_root
    )


def test_backend_failure_is_redacted(monkeypatch) -> None:
    async def _probe(_instance):
        return False, "session_probe_failed"

    monkeypatch.setattr(runtime_health, "_check_session_probe_async", _probe)
    app = _app()
    with TestClient(app.app) as client:
        response = client.get("/_stackemic/ready")
    assert response.status_code == 503
    body = response.json()
    assert set(body.keys()) == {"ok", "code", "checked_at", "hint", "activations", "sync_workers"}
    assert body["code"] == "session_probe_failed"
    expected = _expected_remediation(app).message
    assert body["hint"] == expected


def test_timeout_path_is_redacted(monkeypatch) -> None:
    async def _slow(_instance):
        await anyio.sleep(0.02)
        return False, "session_probe_failed"

    monkeypatch.setattr(runtime_health, "_check_session_probe_async", _slow)
    with TestClient(_app(readiness_timeout_seconds=0.001).app) as client:
        response = client.get("/_stackemic/ready")
    assert response.status_code == 503
    assert response.json()["code"] == "probe_timeout"


def test_successful_readiness_response_shape(monkeypatch) -> None:
    async def _ok(_instance):
        return True, "ok"

    monkeypatch.setattr(runtime_health, "_check_session_probe_async", _ok)
    with TestClient(_app().app) as client:
        response = client.get("/_stackemic/ready")
    assert response.status_code == 200
    body = response.json()
    assert set(body.keys()) == {"ok", "code", "checked_at", "activations", "sync_workers"}
    assert body["ok"] is True
    assert body["code"] == "ok"


def test_readiness_failure_records_metric(monkeypatch) -> None:
    class _Instrumentor:
        def __init__(self) -> None:
            self.codes = []

        def record_readiness_failure(self, failure_code: str) -> None:
            self.codes.append(failure_code)

    async def _probe(_instance):
        return False, "session_probe_failed"

    monkeypatch.setattr(runtime_health, "_check_session_probe_async", _probe)
    app = _app()
    instrumentor = _Instrumentor()
    setattr(app, "_telemetry_instrumentor", instrumentor)

    with TestClient(app.app) as client:
        response = client.get("/_stackemic/ready")

    assert response.status_code == 503
    assert instrumentor.codes == ["session_probe_failed"]


def test_readiness_db_failure_logs_cli_remediation_commands(monkeypatch, caplog) -> None:
    async def _probe(_instance):
        return False, "session_probe_failed"

    monkeypatch.setattr(runtime_health, "_check_session_probe_async", _probe)

    app = _app()
    with caplog.at_level(logging.WARNING, logger="stackemic.runtime.internal.health"):
        with TestClient(app.app) as client:
            response = client.get("/_stackemic/ready")

    assert response.status_code == 503
    records = [
        record
        for record in caplog.records
        if getattr(record, "event", "") == "stackemic.readiness.db_management_guidance"
    ]
    assert records
    guidance = records[-1]
    assert getattr(guidance, "readiness_code", "") == "session_probe_failed"
    cli_commands = list(getattr(guidance, "cli_commands", []))
    expected_commands = list(_expected_remediation(app).commands)
    assert cli_commands == expected_commands
    message = guidance.getMessage()
    assert "STACKEMIC DB MANAGEMENT" in message
    assert "route: readiness.db" in message
    assert "status: failed" in message
    assert expected_commands, "remediation must name at least the upgrade command"
    assert "$ stackemic migrate" not in message


def test_readiness_hint_matches_remediation_for_explicit_project_key(monkeypatch) -> None:
    async def _probe(_instance):
        return False, "session_probe_failed"

    monkeypatch.setattr(runtime_health, "_check_session_probe_async", _probe)
    app = _app(project_key="hyper-backend")
    with TestClient(app.app) as client:
        response = client.get("/_stackemic/ready")

    assert response.status_code == 503
    hint = response.json()["hint"]
    assert hint == _expected_remediation(app).message


def test_readiness_log_commands_match_remediation_and_carry_project_key(
    monkeypatch, caplog
) -> None:
    async def _probe(_instance):
        return False, "session_probe_failed"

    monkeypatch.setattr(runtime_health, "_check_session_probe_async", _probe)
    app = _app(project_key="hyper-backend")
    with caplog.at_level(logging.WARNING, logger="stackemic.runtime.internal.health"):
        with TestClient(app.app) as client:
            response = client.get("/_stackemic/ready")

    assert response.status_code == 503
    records = [
        record
        for record in caplog.records
        if getattr(record, "event", "") == "stackemic.readiness.db_management_guidance"
    ]
    assert records
    guidance = records[-1]
    cli_commands = list(getattr(guidance, "cli_commands", []))
    expected_commands = list(_expected_remediation(app).commands)
    assert cli_commands == expected_commands
    message = guidance.getMessage()
    assert "STACKEMIC DB MANAGEMENT" in message
    assert "route: readiness.db" in message
    assert "project_key: hyper-backend" in message
    assert expected_commands, "remediation must name at least the upgrade command"
    assert "$ stackemic migrate" not in message


def test_devtools_view_redacts_internal_artifact_errors_with_bearer_token(
    monkeypatch, tmp_path
) -> None:
    from stackemic.runtime.devtools import devtools_view_cache

    missing_cache_root = tmp_path / "missing-devtools-view"
    missing_cache_root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(
        devtools_view_cache, "get_project_cache_dir_by_key", lambda _key: missing_cache_root
    )

    app = Stackemic(
        "internal-readiness-devtools-redaction",
        stacks=[Probe],
        database=testing_database_for([Probe]),
        project_root=tmp_path,
        mode="dev",
        runtime_tools={
            "dev": {
                "health": True,
                "devtools": True,
                "loopback": False,
                "tokens": ("internal-token",),
            }
        },
    )

    with TestClient(app.app) as client:
        response = client.get(
            "/_stackemic/devtools/view", headers={"Authorization": "Bearer internal-token"}
        )

    assert response.status_code == 503
    assert response.json() == {"detail": {"error": "artifacts_unavailable"}}


def test_devtools_view_returns_stable_error_codes_for_artifact_decode_error(
    monkeypatch, tmp_path
) -> None:
    from stackemic.runtime.devtools import devtools_view_cache
    from stackemic.runtime.internal import artifact_surface

    cache_root = tmp_path / "cache"
    cache_root.mkdir(parents=True, exist_ok=True)
    (cache_root / "devtools_view.json").write_text("{ not-json }", encoding="utf-8")
    monkeypatch.setattr(
        devtools_view_cache, "get_project_cache_dir_by_key", lambda _key: cache_root
    )
    monkeypatch.setattr(artifact_surface, "ensure_runtime_registration", lambda _request: True)

    app = Stackemic(
        "internal-readiness-devtools-redaction-bad-json",
        stacks=[Probe],
        database=testing_database_for([Probe]),
        project_root=tmp_path,
        mode="dev",
        runtime_tools={
            "dev": {
                "health": True,
                "devtools": True,
                "loopback": True,
                "tokens": ("internal-token",),
            }
        },
    )

    with TestClient(app.app) as client:
        response = client.get(
            "/_stackemic/devtools/view", headers={"Authorization": "Bearer internal-token"}
        )

    assert response.status_code == 503
    body = response.json()
    assert body["detail"]["error"] == "artifacts_unavailable"
    if "code" in body["detail"]:
        assert body["detail"]["code"] == "artifact_cache_invalid_json"
