from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Iterator

import pytest
from stackemic.runtime.application_service import disable_application_runtime
from stackemic.tooling.migrations import (
    CandidateApplicationUpgradeError,
    upgrade_candidate_application,
)
from stackemic.tooling.migrations import upgrade as candidate_upgrade

APPLICATION = "demo"
DATABASE_IDENTITY = "abc"


class _Instance:
    name = APPLICATION
    project_root = Path("/project")


def _status(*, current: bool = True) -> dict[str, Any]:
    return {"current": current, "heads": ["jobs_0001", "r1"], "recorded": [], "unknown": []}


def _migration_receipt(**overrides: Any) -> dict[str, Any]:
    receipt: dict[str, Any] = {
        "application": APPLICATION,
        "backup": None,
        "database": "/x/db",
        "database_identity": DATABASE_IDENTITY,
        "operation": "upgrade",
        "outcome": "applied",
        "changed": True,
        "before": _status(current=False),
        "after": {
            "current": True,
            "heads": ["jobs_0001", "r1"],
            "recorded": ["jobs_0001", "r1"],
            "unknown": [],
        },
    }
    receipt.update(overrides)
    return receipt


def _readiness() -> dict[str, Any]:
    return {
        "artifact_identity": "artifact-identity",
        "runtime_fingerprint": "runtime-fingerprint",
        "runtime_id": "runtime-id",
        "status": "ready",
        "token": "must-not-leak",
        "schema_attestation": {
            "database_identity": DATABASE_IDENTITY,
            "revisions": ["jobs_0001", "r1"],
            "verified": True,
        },
    }


def _stop_receipt() -> dict[str, Any]:
    return {
        "outcome": "stopped",
        "status": "stopped",
        "evidence": {
            "endpoint_available": False,
            "lock_held": False,
            "process_exited": True,
        },
    }


def _runtime_upgrade_stub(events: list[object] | None = None, lease: object | None = None):
    @contextmanager
    def runtime_upgrade(app_name: str, *, timeout_seconds: float) -> Iterator[Any]:
        if events is not None:
            events.append(("stop", app_name, timeout_seconds))
        yield SimpleNamespace(
            maintenance_lease=lease if lease is not None else object(),
            stop_receipt=_stop_receipt(),
        )
        if events is not None:
            events.append("lease_released")

    return runtime_upgrade


def _client_class(readiness: dict[str, Any] | None = None, *, events: list[object] | None = None):
    class RuntimeClient:
        def __init__(self, **kwargs: Any) -> None:
            if events is not None:
                events.append(("client", kwargs))

        def ensure_running(self) -> dict[str, Any]:
            if events is not None:
                events.append("start")
            return readiness if readiness is not None else _readiness()

    return RuntimeClient


def _patch_migration(monkeypatch: pytest.MonkeyPatch, receipt: dict[str, Any], calls=None):
    def fake_upgrade(instance: Any, **kwargs: Any) -> dict[str, Any]:
        if calls is not None:
            calls.append(kwargs)
        return dict(receipt)

    monkeypatch.setattr(candidate_upgrade, "upgrade_application_database", fake_upgrade)


def test_upgrade_candidate_application_refuses_a_disabled_app_before_the_stop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[object] = []
    monkeypatch.setattr(
        candidate_upgrade, "candidate_runtime_upgrade", _runtime_upgrade_stub(events)
    )
    monkeypatch.setattr(candidate_upgrade, "ApplicationRuntimeClient", _client_class(events=events))
    disable_application_runtime(APPLICATION, timeout_seconds=5.0, reason="memory bug")

    with pytest.raises(CandidateApplicationUpgradeError, match="memory bug") as raised:
        upgrade_candidate_application(_Instance(), timeout_seconds=30.0)

    assert raised.value.code == "application_runtime_disabled"
    assert raised.value.receipt["disabled"]["reason"] == "memory bug"
    assert events == []


def test_upgrade_candidate_application_owns_order_lease_and_receipts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[object] = []
    lease = object()
    migration_calls: list[dict[str, Any]] = []

    def fake_upgrade(instance: Any, **kwargs: Any) -> dict[str, Any]:
        events.append(("migrate", kwargs))
        migration_calls.append(kwargs)
        return _migration_receipt()

    def activate(remaining_seconds: float) -> dict[str, str]:
        events.append(("activate", remaining_seconds))
        return {"artifact": "candidate.whl"}

    monkeypatch.setattr(
        candidate_upgrade, "candidate_runtime_upgrade", _runtime_upgrade_stub(events, lease)
    )
    monkeypatch.setattr(candidate_upgrade, "upgrade_application_database", fake_upgrade)
    monkeypatch.setattr(candidate_upgrade, "ApplicationRuntimeClient", _client_class(events=events))

    receipt = upgrade_candidate_application(
        _Instance(),
        timeout_seconds=5.0,
        activate_candidate=activate,
    )

    names = [event[0] if isinstance(event, tuple) else event for event in events]
    assert names == ["stop", "migrate", "activate", "lease_released", "client", "start"]
    assert events[0][1] == APPLICATION
    migrate_kwargs = events[1][1]
    assert migrate_kwargs["maintenance_lease"] is lease
    assert migrate_kwargs["backup_directory"] is None
    assert 0 < migrate_kwargs["lock_timeout"] < 5.0
    assert 0 < events[2][1] < migrate_kwargs["lock_timeout"]
    assert 0 < events[4][1]["startup_timeout_seconds"] < events[2][1]
    assert receipt["operation"] == "candidate_application_upgrade"
    assert receipt["outcome"] == "applied"
    assert receipt["status"] == "ready"
    assert receipt["activation"] == {"artifact": "candidate.whl"}
    assert receipt["migration"]["database_identity"] == DATABASE_IDENTITY
    assert receipt["readiness"]["schema_attestation"]["verified"] is True
    assert "token" not in receipt["readiness"]


def test_upgrade_candidate_application_without_activation_records_null_activation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_migration(monkeypatch, _migration_receipt(outcome="noop", changed=False))
    monkeypatch.setattr(candidate_upgrade, "candidate_runtime_upgrade", _runtime_upgrade_stub())
    monkeypatch.setattr(candidate_upgrade, "ApplicationRuntimeClient", _client_class())

    receipt = upgrade_candidate_application(_Instance(), timeout_seconds=5.0)

    assert receipt["activation"] is None
    assert receipt["outcome"] == "noop"
    assert receipt["status"] == "ready"


def test_upgrade_candidate_application_accepts_backup_with_sha256(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_migration(
        monkeypatch,
        _migration_receipt(backup={"path": "/backups/db.bak", "sha256": "deadbeef"}),
    )
    monkeypatch.setattr(candidate_upgrade, "candidate_runtime_upgrade", _runtime_upgrade_stub())
    monkeypatch.setattr(candidate_upgrade, "ApplicationRuntimeClient", _client_class())

    receipt = upgrade_candidate_application(_Instance(), timeout_seconds=5.0)

    assert receipt["migration"]["backup"]["sha256"] == "deadbeef"
    assert receipt["status"] == "ready"


def test_upgrade_candidate_application_passes_the_backup_directory_to_the_migration(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict[str, Any]] = []
    _patch_migration(monkeypatch, _migration_receipt(), calls)
    monkeypatch.setattr(candidate_upgrade, "candidate_runtime_upgrade", _runtime_upgrade_stub())
    monkeypatch.setattr(candidate_upgrade, "ApplicationRuntimeClient", _client_class())

    upgrade_candidate_application(
        _Instance(), timeout_seconds=5.0, backup_directory=Path("/var/backups/demo")
    )

    assert calls[0]["backup_directory"] == Path("/var/backups/demo")


def test_upgrade_candidate_application_keeps_the_receipt_of_a_partial_migration(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from stackemic.databases.migrations import MigrationError

    partial = {"databases": [{"application": "billing", "outcome": "applied"}]}

    def fail_upgrade(_instance: Any, **_kwargs: Any) -> dict[str, Any]:
        raise MigrationError("migration_alembic_failed", "No.", details={"receipt": partial})

    monkeypatch.setattr(candidate_upgrade, "candidate_runtime_upgrade", _runtime_upgrade_stub())
    monkeypatch.setattr(candidate_upgrade, "upgrade_application_database", fail_upgrade)

    with pytest.raises(CandidateApplicationUpgradeError) as exc_info:
        upgrade_candidate_application(_Instance(), timeout_seconds=5.0)

    assert exc_info.value.code == "candidate_application_upgrade_migration_failed"
    assert exc_info.value.receipt["migration"] == partial


def test_upgrade_candidate_application_wraps_activation_failure_with_partial_receipt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_migration(monkeypatch, _migration_receipt())
    monkeypatch.setattr(candidate_upgrade, "candidate_runtime_upgrade", _runtime_upgrade_stub())

    def fail_activation(_remaining_seconds: float) -> None:
        raise RuntimeError("activation failed")

    with pytest.raises(CandidateApplicationUpgradeError) as exc_info:
        upgrade_candidate_application(
            _Instance(),
            timeout_seconds=5.0,
            activate_candidate=fail_activation,
        )

    assert exc_info.value.code == "candidate_application_upgrade_activation_failed"
    assert exc_info.value.receipt["stop"]["outcome"] == "stopped"
    assert exc_info.value.receipt["migration"]["outcome"] == "applied"


def test_upgrade_candidate_application_rejects_readiness_identity_drift(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_migration(monkeypatch, _migration_receipt())
    monkeypatch.setattr(candidate_upgrade, "candidate_runtime_upgrade", _runtime_upgrade_stub())

    readiness = _readiness()
    readiness["schema_attestation"]["database_identity"] = "other-database"
    monkeypatch.setattr(candidate_upgrade, "ApplicationRuntimeClient", _client_class(readiness))

    cleanup: list[tuple[str, float]] = []

    def stop_runtime(
        app_name: str,
        *,
        timeout_seconds: float,
        expected_runtime_id: str | None = None,
        **_kwargs: Any,
    ) -> dict[str, str]:
        cleanup.append((app_name, timeout_seconds))
        assert expected_runtime_id == "runtime-id"
        return {"outcome": "stopped", "status": "absent"}

    monkeypatch.setattr(candidate_upgrade, "stop_application_runtime", stop_runtime)

    with pytest.raises(CandidateApplicationUpgradeError) as exc_info:
        upgrade_candidate_application(_Instance(), timeout_seconds=5.0)

    assert exc_info.value.code == "candidate_application_upgrade_readiness_mismatch"
    assert exc_info.value.receipt["cleanup"]["outcome"] == "stopped"
    assert cleanup and cleanup[0][0] == APPLICATION
    assert "token" not in exc_info.value.receipt["readiness"]


@pytest.mark.parametrize(
    "mutate",
    [
        pytest.param(
            lambda r: r["schema_attestation"].update(revisions=["jobs_0001", "r0"]),
            id="application-revision",
        ),
        pytest.param(
            lambda r: r["schema_attestation"].update(revisions=["r1"]),
            id="framework-revision-missing",
        ),
        pytest.param(
            lambda r: r["schema_attestation"].update(verified=False),
            id="not-verified",
        ),
        pytest.param(lambda r: r.update(status="starting"), id="not-ready"),
    ],
)
def test_upgrade_candidate_application_rejects_attestation_that_does_not_match_migration(
    monkeypatch: pytest.MonkeyPatch,
    mutate: Any,
) -> None:
    _patch_migration(monkeypatch, _migration_receipt())
    monkeypatch.setattr(candidate_upgrade, "candidate_runtime_upgrade", _runtime_upgrade_stub())
    readiness = _readiness()
    mutate(readiness)
    monkeypatch.setattr(candidate_upgrade, "ApplicationRuntimeClient", _client_class(readiness))
    monkeypatch.setattr(
        candidate_upgrade,
        "stop_application_runtime",
        lambda *_args, **_kwargs: {"outcome": "stopped", "status": "absent"},
    )

    with pytest.raises(CandidateApplicationUpgradeError) as exc_info:
        upgrade_candidate_application(_Instance(), timeout_seconds=5.0)

    assert exc_info.value.code == "candidate_application_upgrade_readiness_mismatch"
    assert exc_info.value.receipt["cleanup"]["outcome"] == "stopped"


def test_upgrade_candidate_application_does_not_stop_unidentified_runtime(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_migration(monkeypatch, _migration_receipt())
    monkeypatch.setattr(candidate_upgrade, "candidate_runtime_upgrade", _runtime_upgrade_stub())

    readiness = _readiness()
    del readiness["runtime_id"]
    monkeypatch.setattr(candidate_upgrade, "ApplicationRuntimeClient", _client_class(readiness))
    monkeypatch.setattr(
        candidate_upgrade,
        "stop_application_runtime",
        lambda *_args, **_kwargs: pytest.fail(
            "cleanup must not target an unidentified runtime generation"
        ),
    )

    with pytest.raises(CandidateApplicationUpgradeError) as exc_info:
        upgrade_candidate_application(_Instance(), timeout_seconds=5.0)

    assert exc_info.value.code == "candidate_application_upgrade_readiness_mismatch"
    assert exc_info.value.receipt["cleanup"] == {
        "outcome": "skipped",
        "reason": "runtime_id_unavailable",
        "status": "unknown",
    }


def test_upgrade_candidate_application_wraps_startup_failure_without_unpinned_stop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_migration(monkeypatch, _migration_receipt())
    monkeypatch.setattr(candidate_upgrade, "candidate_runtime_upgrade", _runtime_upgrade_stub())

    class RuntimeClient:
        def __init__(self, **_kwargs: Any) -> None:
            pass

        def ensure_running(self) -> dict[str, Any]:
            raise RuntimeError("startup failed")

    monkeypatch.setattr(candidate_upgrade, "ApplicationRuntimeClient", RuntimeClient)
    monkeypatch.setattr(
        candidate_upgrade,
        "stop_application_runtime",
        lambda *_args, **_kwargs: pytest.fail(
            "startup failure without runtime ID must not stop an unknown generation"
        ),
    )

    with pytest.raises(CandidateApplicationUpgradeError) as exc_info:
        upgrade_candidate_application(_Instance(), timeout_seconds=5.0)

    assert exc_info.value.code == "candidate_application_upgrade_startup_failed"
    assert exc_info.value.receipt["cleanup"]["outcome"] == "skipped"
    assert exc_info.value.receipt["cleanup"]["status"] == "unknown"


@pytest.mark.parametrize("timeout", [0.0, -1.0, float("inf"), float("nan")])
def test_upgrade_candidate_application_rejects_invalid_timeout(
    monkeypatch: pytest.MonkeyPatch,
    timeout: float,
) -> None:
    monkeypatch.setattr(
        candidate_upgrade,
        "candidate_runtime_upgrade",
        lambda *_args, **_kwargs: pytest.fail("invalid timeout must not stop the runtime"),
    )
    monkeypatch.setattr(
        candidate_upgrade,
        "upgrade_application_database",
        lambda *_args, **_kwargs: pytest.fail("invalid timeout must not migrate"),
    )

    with pytest.raises(CandidateApplicationUpgradeError) as exc_info:
        upgrade_candidate_application(_Instance(), timeout_seconds=timeout)

    assert exc_info.value.code == "candidate_application_upgrade_timeout_invalid"


@pytest.mark.parametrize(
    "receipt_overrides",
    [
        pytest.param({"outcome": "failed"}, id="unknown-outcome"),
        pytest.param({"outcome": None}, id="null-outcome"),
        pytest.param({"database_identity": None}, id="missing-identity"),
        pytest.param({"database_identity": ["not", "an", "identity"]}, id="malformed-identity"),
        pytest.param({"backup": {"path": "/b"}}, id="backup-without-sha256"),
        pytest.param({"backup": {"sha256": ""}}, id="backup-empty-sha256"),
    ],
)
def test_upgrade_candidate_application_rejects_invalid_migration_receipt(
    monkeypatch: pytest.MonkeyPatch,
    receipt_overrides: dict[str, Any],
) -> None:
    receipt = _migration_receipt()
    for key, value in receipt_overrides.items():
        if value is None and key != "outcome":
            del receipt[key]
        else:
            receipt[key] = value
    _patch_migration(monkeypatch, receipt)
    monkeypatch.setattr(candidate_upgrade, "candidate_runtime_upgrade", _runtime_upgrade_stub())
    monkeypatch.setattr(
        candidate_upgrade,
        "ApplicationRuntimeClient",
        lambda **_kwargs: pytest.fail("invalid migration receipt must not start the runtime"),
    )

    with pytest.raises(CandidateApplicationUpgradeError) as exc_info:
        upgrade_candidate_application(_Instance(), timeout_seconds=5.0)

    assert exc_info.value.code in {
        "candidate_application_upgrade_migration_receipt_invalid",
        "candidate_application_upgrade_backup_receipt_invalid",
    }


def test_upgrade_candidate_application_requires_complete_stop_proof(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    migrations: list[object] = []

    @contextmanager
    def runtime_upgrade(_app_name: str, *, timeout_seconds: float) -> Iterator[Any]:
        del timeout_seconds
        yield SimpleNamespace(
            maintenance_lease=object(),
            stop_receipt={
                "outcome": "stopped",
                "status": "stopped",
                "evidence": {
                    "endpoint_available": True,
                    "lock_held": False,
                    "process_exited": True,
                },
            },
        )

    monkeypatch.setattr(candidate_upgrade, "candidate_runtime_upgrade", runtime_upgrade)
    monkeypatch.setattr(
        candidate_upgrade,
        "upgrade_application_database",
        lambda *_args, **_kwargs: migrations.append("migrate"),
    )

    with pytest.raises(CandidateApplicationUpgradeError) as exc_info:
        upgrade_candidate_application(_Instance(), timeout_seconds=5.0)

    assert exc_info.value.code == "candidate_application_upgrade_stop_receipt_invalid"
    assert migrations == []


def test_upgrade_candidate_application_cleanup_uses_only_remaining_deadline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_migration(monkeypatch, _migration_receipt())
    monkeypatch.setattr(candidate_upgrade, "candidate_runtime_upgrade", _runtime_upgrade_stub())

    readiness = _readiness()
    readiness["schema_attestation"]["verified"] = False
    monkeypatch.setattr(candidate_upgrade, "ApplicationRuntimeClient", _client_class(readiness))

    cleanup_timeouts: list[float] = []

    def stop_runtime(_app_name: str, *, timeout_seconds: float, **_kwargs: Any) -> dict[str, str]:
        cleanup_timeouts.append(timeout_seconds)
        return {"outcome": "stopped", "status": "stopped"}

    clock = iter((10.0, 10.1, 10.2, 10.3, 10.4, 14.8))
    monkeypatch.setattr(candidate_upgrade, "time", SimpleNamespace(monotonic=lambda: next(clock)))
    monkeypatch.setattr(candidate_upgrade, "stop_application_runtime", stop_runtime)

    with pytest.raises(CandidateApplicationUpgradeError):
        upgrade_candidate_application(_Instance(), timeout_seconds=5.0)

    assert cleanup_timeouts == [pytest.approx(0.2)]
