from __future__ import annotations

import pytest
from stackemic import GET, BaseModel, Stack, Stackemic
from stackemic.plugins.telemetry import Telemetry
from stackemic.tooling.testing.helpers import testing_database_for


class TelemetryProbe(Stack(BaseModel)):
    @GET("ping")
    def ping(self):
        return {"ok": True}


def test_telemetry_required_fails_startup_when_otel_unavailable(monkeypatch) -> None:
    import stackemic.plugins.telemetry.plugin as bootstrap

    monkeypatch.setattr(bootstrap, "OTEL_AVAILABLE", False)

    with pytest.raises(RuntimeError, match="Telemetry is required"):
        Stackemic(
            "telemetry-required-fail",
            stacks=[TelemetryProbe],
            database=testing_database_for([TelemetryProbe]),
            plugins=[Telemetry(enabled=True, required=True)],
        )


def test_telemetry_optional_does_not_fail_startup_when_otel_unavailable(monkeypatch) -> None:
    import stackemic.plugins.telemetry.plugin as bootstrap

    monkeypatch.setattr(bootstrap, "OTEL_AVAILABLE", False)

    app = Stackemic(
        "telemetry-optional-ok",
        stacks=[TelemetryProbe],
        database=testing_database_for([TelemetryProbe]),
        plugins=[Telemetry(enabled=False, required=False)],
    )
    assert app.app is not None
