"""Deadlines of private methods.

A private method gets the request deadline of its application, or the
``resilience.timeout_seconds`` of its owner class instead. A timeout names the
operation. A detached synchronous method that runs a long SQLite statement is
interrupted, so it rolls back and releases the write lock.
"""

from __future__ import annotations

import time
import warnings
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import text
from stackemic import BaseModel, Session, Stack, Stackemic
from stackemic.core.errors import RequestTimeoutError, SQLiteBusyTimeoutWarning
from stackemic.databases import SQLite
from stackemic.plugins.sdk import (
    PluginContext,
    PluginContribution,
    PrivateMethodBinding,
    PrivateMethodInvoker,
)
from stackemic.tooling.testing.helpers import LifespanTestClient as TestClient

pytestmark = pytest.mark.integration

# A statement that never ends: it holds the write lock of its transaction until it is interrupted.
_NEVER_ENDS = (
    "WITH RECURSIVE r(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM r) SELECT count(*) FROM r"
)


class DeadlineRecord(Stack(BaseModel)):
    __tablename__ = "deadline_records"

    value: str

    def write(self, value: str) -> dict[str, Any]:
        Session.add(DeadlineRecord(value=value))
        Session.flush()
        return {"value": value}

    def sleep_past_deadline(self, seconds: float) -> dict[str, Any]:
        time.sleep(seconds)
        return {"slept": seconds}

    async def sleep_past_deadline_async(self, seconds: float) -> dict[str, Any]:
        import anyio

        await anyio.sleep(seconds)
        return {"slept": seconds}

    def write_then_run_long_statement(self, value: str) -> dict[str, Any]:
        Session.add(DeadlineRecord(value=value))
        Session.flush()
        Session.execute(text(_NEVER_ENDS)).scalar_one()
        return {"value": value}


class LongDeadlineRecord(Stack(BaseModel)):
    __tablename__ = "long_deadline_records"
    __resilience__ = {"timeout_seconds": 2.0}

    value: str

    def sleep_past_deadline(self, seconds: float) -> dict[str, Any]:
        time.sleep(seconds)
        return {"slept": seconds}


class ShortDeadlineRecord(Stack(BaseModel)):
    __tablename__ = "short_deadline_records"
    __resilience__ = {"timeout_seconds": 0.1}

    value: str

    def sleep_past_deadline(self, seconds: float) -> dict[str, Any]:
        time.sleep(seconds)
        return {"slept": seconds}


_METHODS = (
    DeadlineRecord.write,
    DeadlineRecord.sleep_past_deadline,
    DeadlineRecord.sleep_past_deadline_async,
    DeadlineRecord.write_then_run_long_statement,
    LongDeadlineRecord.sleep_past_deadline,
    ShortDeadlineRecord.sleep_past_deadline,
)


class _DeadlinePlugin:
    name = "deadlines"

    def __init__(self) -> None:
        self.private: PrivateMethodInvoker | None = None

    def _bind(self, private: PrivateMethodInvoker) -> None:
        self.private = private

    def build(self, ctx: PluginContext) -> PluginContribution:
        return PluginContribution(
            private_method_bindings=(PrivateMethodBinding(methods=_METHODS, bind=self._bind),)
        )

    def require_private(self) -> PrivateMethodInvoker:
        assert self.private is not None
        return self.private


def _runtime(
    tmp_path: Path, plugin: _DeadlinePlugin, *, request_timeout_seconds: float, **sqlite: Any
) -> Stackemic:
    sqlite.setdefault("busy_timeout_seconds", 0.05)
    return Stackemic(
        "private-deadlines",
        stacks=[DeadlineRecord, LongDeadlineRecord, ShortDeadlineRecord],
        database=SQLite(str(tmp_path / "deadlines.db"), **sqlite),
        plugins=[plugin],
        mode="dev",
        schema_management={"mode": "bootstrap"},
        policy_defaults={"auth": {"enabled": False, "required": False}},
        request_timeout_seconds=request_timeout_seconds,
        project_root=tmp_path,
    )


def _values(runtime: Stackemic) -> list[str]:
    with runtime.database_runtime.session_local() as session:
        return [row.value for row in session.query(DeadlineRecord).order_by(DeadlineRecord.id)]


def test_a_sync_private_method_timeout_names_the_operation(tmp_path: Path) -> None:
    plugin = _DeadlinePlugin()
    runtime = _runtime(tmp_path, plugin, request_timeout_seconds=0.1)
    with TestClient(runtime.app):
        with pytest.raises(RequestTimeoutError) as caught:
            plugin.require_private().run(DeadlineRecord.sleep_past_deadline, {"seconds": 0.5})

    assert "DeadlineRecord.sleep_past_deadline" in str(caught.value)
    assert caught.value.details == {
        "operation": "DeadlineRecord.sleep_past_deadline",
        "timeout_seconds": 0.1,
        "execution": "detached",
    }


def test_an_async_private_method_timeout_names_the_operation(tmp_path: Path) -> None:
    plugin = _DeadlinePlugin()
    runtime = _runtime(tmp_path, plugin, request_timeout_seconds=0.1)
    with TestClient(runtime.app):
        with pytest.raises(RequestTimeoutError) as caught:
            plugin.require_private().run(DeadlineRecord.sleep_past_deadline_async, {"seconds": 0.5})

    assert "DeadlineRecord.sleep_past_deadline_async" in str(caught.value)
    assert caught.value.details == {
        "operation": "DeadlineRecord.sleep_past_deadline_async",
        "timeout_seconds": 0.1,
        "execution": "cancelled",
    }


def test_an_owner_resilience_timeout_can_be_longer_than_the_request_timeout(
    tmp_path: Path,
) -> None:
    plugin = _DeadlinePlugin()
    runtime = _runtime(tmp_path, plugin, request_timeout_seconds=0.1)
    with TestClient(runtime.app):
        result = plugin.require_private().run(
            LongDeadlineRecord.sleep_past_deadline, {"seconds": 0.3}
        )

    assert result == {"slept": 0.3}


def test_an_owner_resilience_timeout_can_be_shorter_than_the_request_timeout(
    tmp_path: Path,
) -> None:
    plugin = _DeadlinePlugin()
    runtime = _runtime(tmp_path, plugin, request_timeout_seconds=30)
    with TestClient(runtime.app):
        with pytest.raises(RequestTimeoutError) as caught:
            plugin.require_private().run(ShortDeadlineRecord.sleep_past_deadline, {"seconds": 0.5})

    assert caught.value.details["timeout_seconds"] == 0.1


def test_a_detached_long_statement_is_interrupted_and_releases_the_write_lock(
    tmp_path: Path,
) -> None:
    plugin = _DeadlinePlugin()
    runtime = _runtime(
        tmp_path, plugin, request_timeout_seconds=0.3, journal_mode="wal", busy_timeout_seconds=0.2
    )
    with TestClient(runtime.app):
        private = plugin.require_private()
        with pytest.raises(RequestTimeoutError):
            private.run(DeadlineRecord.write_then_run_long_statement, {"value": "stuck"})

        started = time.monotonic()
        result = private.run(DeadlineRecord.write, {"value": "next"})
        waited = time.monotonic() - started

    assert result == {"value": "next"}
    assert waited < 1.0
    assert _values(runtime) == ["next"]


def test_a_busy_timeout_that_reaches_the_request_timeout_warns(tmp_path: Path) -> None:
    with pytest.warns(SQLiteBusyTimeoutWarning, match="request_timeout_seconds") as caught:
        _runtime(tmp_path, _DeadlinePlugin(), request_timeout_seconds=10, busy_timeout_seconds=10)

    [warning] = [w for w in caught if issubclass(w.category, SQLiteBusyTimeoutWarning)]
    assert Path(warning.filename) == Path(__file__)


def test_a_busy_timeout_below_the_request_timeout_does_not_warn(tmp_path: Path) -> None:
    with warnings.catch_warnings():
        warnings.simplefilter("error", SQLiteBusyTimeoutWarning)
        _runtime(tmp_path, _DeadlinePlugin(), request_timeout_seconds=30, busy_timeout_seconds=5)
        Stackemic(
            "private-deadlines",
            stacks=[DeadlineRecord],
            database=SQLite(str(tmp_path / "default.db")),
            mode="dev",
            schema_management={"mode": "bootstrap"},
            project_root=tmp_path,
        )


def test_an_in_memory_database_gives_no_lock_wait_warning() -> None:
    # Its one connection cannot wait for the lock of another writer.
    Stackemic(
        "memory-timeout",
        stacks=[DeadlineRecord],
        database=SQLite(),
        mode="dev",
        request_timeout_seconds=0.1,
    )
