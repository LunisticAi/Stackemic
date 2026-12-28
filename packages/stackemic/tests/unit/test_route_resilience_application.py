from __future__ import annotations

import pytest
from stackemic import POST, BaseModel, Stack, Stackemic
from stackemic.databases import SQLite
from stackemic.errors import ConcurrencyLimitError, RequestTimeoutError
from stackemic.tooling.testing.helpers import testing_database_for


class SyncTimeoutRoute(Stack(BaseModel)):
    __tablename__ = "sync_timeout_routes"

    @POST("run", resilience={"timeout_seconds": 0.01})
    def run(self):
        return "completed"


def test_application_accepts_execution_timeout_for_sync_route() -> None:
    runtime = Stackemic(
        "sync-timeout-route",
        stacks=[SyncTimeoutRoute],
        database=testing_database_for([SyncTimeoutRoute]),
        policy_defaults={"auth": {"enabled": False}},
    )

    route = next(route for route in runtime.config.routes if route.method_name == "run")
    assert route.options.policies["resilience"]["timeout_seconds"] == 0.01


def test_application_rejects_unknown_default_resilience_field() -> None:
    with pytest.raises(ValueError, match="resilience contains unsupported fields: retry"):
        Stackemic(
            "unknown-resilience-default",
            stacks=[],
            database=SQLite(),
            policy_defaults={"resilience": {"retry": 2}},
        )


def test_public_timeout_and_concurrency_errors_are_exported() -> None:
    assert RequestTimeoutError.code == "request_timeout"
    assert ConcurrencyLimitError.code == "concurrency_limit_exceeded"
