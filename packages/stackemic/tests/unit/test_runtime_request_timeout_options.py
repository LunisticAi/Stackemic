from __future__ import annotations

import pytest
from stackemic.runtime.boot.config.options import (
    normalize_runtime_options,
    normalize_schema_management_option,
)
from stackemic.runtime.services.schema_management import SchemaManagementConfig
from stackemic.runtime.stackemic import Stackemic


def test_normalize_runtime_options_validates_request_timeout_seconds() -> None:
    values = normalize_runtime_options(
        prefix="/api/",
        cors=False,
        mode="auto",
        runtime_tools=None,
        readiness_timeout_seconds=0.5,
        request_timeout_seconds=12,
        shutdown_timeout_seconds=3,
        sync_worker_limit=17,
    )
    assert values[0] == "/api"
    assert values[4] == 0.5
    assert values[5] == 12.0
    assert values[6] == 3.0
    assert values[7] == 17


def test_normalize_runtime_options_rejects_non_positive_request_timeout_seconds() -> None:
    try:
        normalize_runtime_options(
            prefix="",
            cors=False,
            mode="auto",
            runtime_tools=None,
            readiness_timeout_seconds=0.5,
            request_timeout_seconds=0,
            shutdown_timeout_seconds=3,
            sync_worker_limit=17,
        )
    except ValueError as exc:
        assert str(exc) == "request_timeout_seconds must be > 0"
    else:  # pragma: no cover
        raise AssertionError("Expected ValueError for request_timeout_seconds <= 0")


@pytest.mark.parametrize(
    ("option", "value"),
    [("shutdown_timeout_seconds", 0), ("sync_worker_limit", 0)],
)
def test_normalize_runtime_options_rejects_non_positive_worker_limits(
    option: str,
    value: float,
) -> None:
    kwargs = {
        "prefix": "",
        "cors": False,
        "mode": "auto",
        "runtime_tools": None,
        "readiness_timeout_seconds": 0.5,
        "request_timeout_seconds": 12,
        "shutdown_timeout_seconds": 3,
        "sync_worker_limit": 17,
    }
    kwargs[option] = value

    with pytest.raises(ValueError, match=f"{option} must be > 0"):
        normalize_runtime_options(**kwargs)


def test_stackemic_forwards_request_timeout_seconds_to_initializer(monkeypatch) -> None:
    from stackemic.databases import SQLite

    captured: dict[str, object] = {}

    def _fake_configure(instance, **kwargs):
        captured.update(kwargs)

    monkeypatch.setattr("stackemic.runtime.stackemic.configure_stackemic_instance", _fake_configure)

    Stackemic(
        "test",
        stacks=[],
        database=SQLite(),
        request_timeout_seconds=9.5,
        shutdown_timeout_seconds=2.5,
        sync_worker_limit=23,
    )

    assert captured["request_timeout_seconds"] == 9.5
    assert captured["shutdown_timeout_seconds"] == 2.5
    assert captured["sync_worker_limit"] == 23


def test_stackemic_forwards_mode_and_runtime_tools_to_initializer(monkeypatch) -> None:
    from stackemic.databases import SQLite

    captured: dict[str, object] = {}

    def _fake_configure(instance, **kwargs):
        captured.update(kwargs)

    monkeypatch.setattr("stackemic.runtime.stackemic.configure_stackemic_instance", _fake_configure)

    Stackemic(
        "test",
        stacks=[],
        database=SQLite(),
        mode="prod",
        runtime_tools="dev",
    )

    assert captured["mode"] == "prod"
    assert captured["runtime_tools"] == "dev"


def test_stackemic_rejects_legacy_runtime_tool_keyword_as_unexpected_keyword() -> None:
    from stackemic.databases import SQLite

    legacy_kwarg = "internal_" + "surfaces"
    with pytest.raises(
        TypeError,
        match=f"Stackemic\\(\\) got an unexpected keyword argument '{legacy_kwarg}'",
    ):
        Stackemic("test", stacks=[], database=SQLite(), **{legacy_kwarg: {}})


def test_schema_management_defaults_are_mode_sensitive_and_fail_closed() -> None:
    development = normalize_schema_management_option(None, runtime_mode="dev")
    production = normalize_schema_management_option(None, runtime_mode="prod")

    assert development.mode == "bootstrap"
    assert production.mode == "verify"


def test_normalize_schema_management_option_rejects_auto_apply_mode() -> None:
    with pytest.raises(
        ValueError,
        match="schema_management.mode must be one of: bootstrap, verify",
    ):
        normalize_schema_management_option(
            {"mode": "auto_apply"},
            runtime_mode="prod",
        )


@pytest.mark.parametrize(
    "schema_management",
    [
        {"mode": "bootstrap"},
        SchemaManagementConfig(mode="bootstrap"),
    ],
)
def test_production_rejects_development_bootstrap_before_database_creation(
    schema_management: object,
    tmp_path,
) -> None:
    from stackemic.databases import SQLite

    database = tmp_path / "production.sqlite3"

    with pytest.raises(
        ValueError,
        match="Development schema bootstrap is forbidden in production",
    ):
        Stackemic(
            "production",
            stacks=[],
            database=SQLite(str(database)),
            mode="prod",
            schema_management=schema_management,
            project_root=tmp_path,
        )

    assert not database.exists()


def test_stackemic_forwards_schema_management_to_initializer(monkeypatch) -> None:
    from stackemic.databases import SQLite

    captured: dict[str, object] = {}

    def _fake_configure(instance, **kwargs):
        captured.update(kwargs)

    monkeypatch.setattr("stackemic.runtime.stackemic.configure_stackemic_instance", _fake_configure)

    Stackemic("test", stacks=[], database=SQLite(), schema_management={"mode": "verify"})

    assert captured["schema_management"] == {"mode": "verify"}
