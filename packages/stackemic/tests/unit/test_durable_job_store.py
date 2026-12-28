from __future__ import annotations

import math
import sqlite3
import time

import pytest
from sqlalchemy.exc import OperationalError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError
from stackemic import JobsConfig
from stackemic.core.identity.ownership import EndpointOwnership
from stackemic.runtime.jobs.contention import (
    contention_backoff_seconds,
    is_job_store_contention,
)
from stackemic.runtime.jobs.context import namespaced_job_key, public_job_key
from stackemic.runtime.jobs.store import canonical_json


def test_job_idempotency_namespace_includes_project_and_application_owner() -> None:
    first = EndpointOwnership("first-project", "billing", "invoice.create")
    second = EndpointOwnership("second-project", "billing", "invoice.create")
    third = EndpointOwnership("first-project", "support", "invoice.create")

    keys = {
        namespaced_job_key(first, "same-key"),
        namespaced_job_key(second, "same-key"),
        namespaced_job_key(third, "same-key"),
    }

    assert len(keys) == 3
    assert {public_job_key(key) for key in keys} == {"same-key"}


@pytest.mark.parametrize(
    "payload",
    [
        {"callable": lambda: None},
        {"set": {1, 2}},
        {"nan": math.nan},
        {1: "non-string-key"},
        {"tuple": (1, 2)},
    ],
)
def test_job_payload_requires_strict_json(payload) -> None:
    with pytest.raises(TypeError, match="JSON-serializable"):
        canonical_json(payload, label="job payload")


def test_job_payload_fingerprint_is_canonical() -> None:
    first, first_hash = canonical_json({"b": 2, "a": 1}, label="job payload")
    second, second_hash = canonical_json({"a": 1, "b": 2}, label="job payload")
    assert first == second == '{"a":1,"b":2}'
    assert first_hash == second_hash


def test_job_payload_rejects_cyclic_containers_without_recursion_error() -> None:
    cyclic: dict[str, object] = {}
    cyclic["self"] = cyclic
    with pytest.raises(TypeError, match="JSON-serializable"):
        canonical_json(cyclic, label="job payload")


def test_checkpoint_payload_size_is_measured_as_encoded_utf8() -> None:
    encoded, _ = canonical_json(
        {"text": "é"},
        label="checkpoint payload",
        max_bytes=len('{"text":"é"}'.encode("utf-8")),
    )
    assert encoded == '{"text":"é"}'

    with pytest.raises(ValueError, match="checkpoint payload exceeds 12 encoded bytes"):
        canonical_json(
            {"text": "é"},
            label="checkpoint payload",
            max_bytes=12,
        )


def test_jobs_config_derives_and_validates_heartbeat_and_attempt_settings() -> None:
    config = JobsConfig(
        lease_seconds=12,
        sqlite_busy_timeout_seconds=0.02,
        contention_backoff_initial_seconds=0.01,
        contention_backoff_max_seconds=0.08,
    )
    assert config.resolved_heartbeat_interval_seconds == 4

    with pytest.raises(ValueError, match="heartbeat_interval_seconds must be > 0"):
        JobsConfig(heartbeat_interval_seconds=0)
    with pytest.raises(ValueError, match="no greater than one-third"):
        JobsConfig(lease_seconds=3, heartbeat_interval_seconds=2)
    with pytest.raises(ValueError, match="cancellation_grace_seconds must be >= 0"):
        JobsConfig(cancellation_grace_seconds=-1)
    with pytest.raises(ValueError, match="checkpoint_payload_max_bytes must be >= 2"):
        JobsConfig(checkpoint_payload_max_bytes=1)
    with pytest.raises(ValueError, match="attempt_timeout_seconds must be > 0"):
        JobsConfig(attempt_timeout_seconds=0)
    with pytest.raises(ValueError, match="max_concurrent_jobs must be >= 1"):
        JobsConfig(max_concurrent_jobs=0)
    with pytest.raises(ValueError, match="sqlite_busy_timeout_seconds must be > 0"):
        JobsConfig(sqlite_busy_timeout_seconds=0)
    with pytest.raises(ValueError, match="contention_backoff_initial_seconds must be > 0"):
        JobsConfig(contention_backoff_initial_seconds=0)
    with pytest.raises(
        ValueError,
        match="contention_backoff_max_seconds must be no less than",
    ):
        JobsConfig(
            contention_backoff_initial_seconds=0.2,
            contention_backoff_max_seconds=0.1,
        )


def _sqlite_operational_error(code: int) -> OperationalError:
    original = sqlite3.OperationalError("database is locked")
    original.sqlite_errorcode = code
    return OperationalError("BEGIN IMMEDIATE", {}, original)


@pytest.mark.parametrize(
    "code",
    [
        sqlite3.SQLITE_BUSY,
        sqlite3.SQLITE_LOCKED,
        sqlite3.SQLITE_BUSY | (2 << 8),
        sqlite3.SQLITE_LOCKED | (1 << 8),
    ],
)
def test_contention_classifier_uses_primary_sqlite_result_code(code: int) -> None:
    assert is_job_store_contention(_sqlite_operational_error(code)) is True


def test_contention_classifier_rejects_unrelated_errors() -> None:
    assert is_job_store_contention(_sqlite_operational_error(sqlite3.SQLITE_ERROR)) is False
    assert is_job_store_contention(RuntimeError("database is locked")) is False
    assert is_job_store_contention(TimeoutError("not a pool checkout")) is False


def test_contention_classifier_accepts_a_pool_checkout_timeout() -> None:
    error = PoolTimeoutError("QueuePool limit of size 8 overflow 0 reached, connection timed out")

    assert is_job_store_contention(error) is True


def test_contention_backoff_is_bounded_equal_jitter() -> None:
    assert contention_backoff_seconds(
        failure_count=1,
        initial_seconds=0.02,
        maximum_seconds=0.08,
        random_value=0.0,
    ) == pytest.approx(0.01)
    assert contention_backoff_seconds(
        failure_count=20,
        initial_seconds=0.02,
        maximum_seconds=0.08,
        random_value=1.0,
    ) == pytest.approx(0.08)


def test_job_store_carries_node_id_and_dispatch_provenance(tmp_path) -> None:
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from stackemic.runtime.jobs.schema import job_schema_tables
    from stackemic.runtime.jobs.store import JobStore

    engine = create_engine(f"sqlite:///{tmp_path / 'jobs.db'}")
    for table in job_schema_tables():
        table.create(engine)
    factory = sessionmaker(bind=engine)
    store = JobStore(
        application="app",
        engine=engine,
        session_factory=factory,
        sqlite_busy_timeout_seconds=1,
        node_id="n" * 64,
    )
    with factory() as session:
        handle = store.enqueue(
            session,
            operation="op",
            payload={"a": 1},
            idempotency_key="dispatch:o:d:1",
            max_attempts=2,
            request_id=None,
            origin_node="o" * 64,
            dispatch_id="d",
            dispatch_generation=1,
        )
        session.commit()
        assert handle.node_id == "n" * 64
        again = store.enqueue(
            session,
            operation="op",
            payload={"a": 1},
            idempotency_key="dispatch:o:d:1",
            max_attempts=2,
            request_id=None,
        )
        assert again.node_id == "n" * 64
    claimed = store.claim(worker_id="w", lease_seconds=5)
    assert claimed is not None
    assert (claimed.origin_node, claimed.dispatch_id, claimed.dispatch_generation) == (
        "o" * 64,
        "d",
        1,
    )
    status = store.get(handle.id)
    assert status is not None and status.node_id == "n" * 64


def _store(tmp_path, live=None):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from stackemic.runtime.jobs.schema import job_schema_tables
    from stackemic.runtime.jobs.store import JobStore

    engine = create_engine(f"sqlite:///{tmp_path / 'jobs.db'}")
    for table in job_schema_tables():
        table.create(engine)
    factory = sessionmaker(bind=engine)
    store = JobStore(
        application="app",
        engine=engine,
        session_factory=factory,
        sqlite_busy_timeout_seconds=1,
        node_id=None,
        live=live,
    )
    return store, factory


def _enqueue(store, factory, operation: str, key: str) -> None:
    with factory() as session:
        store.enqueue(
            session,
            operation=operation,
            payload={},
            idempotency_key=key,
            max_attempts=2,
            request_id=None,
        )
        session.commit()


def test_a_running_limit_holds_further_jobs_of_the_operation(tmp_path) -> None:
    store, factory = _store(tmp_path)
    for key in ("drain-1", "drain-2"):
        _enqueue(store, factory, "drain", key)
    _enqueue(store, factory, "other", "other-1")
    limits = {"drain": 1}
    now = time.time() + 1

    first = store.claim(worker_id="w1", lease_seconds=60, now=now, running_limits=limits)
    second = store.claim(worker_id="w2", lease_seconds=60, now=now, running_limits=limits)
    third = store.claim(worker_id="w3", lease_seconds=60, now=now, running_limits=limits)

    assert first is not None and first.operation == "drain"
    assert second is not None and second.operation == "other"
    assert third is None


def test_an_expired_lease_does_not_count_against_the_running_limit(tmp_path) -> None:
    store, factory = _store(tmp_path)
    for key in ("drain-1", "drain-2"):
        _enqueue(store, factory, "drain", key)
    limits = {"drain": 1}
    now = time.time() + 1

    first = store.claim(worker_id="w1", lease_seconds=10, now=now, running_limits=limits)
    later = store.claim(worker_id="w2", lease_seconds=10, now=now + 100, running_limits=limits)

    assert first is not None and later is not None
    assert later.operation == "drain"


def test_without_limits_every_pending_job_can_run(tmp_path) -> None:
    store, factory = _store(tmp_path)
    for key in ("drain-1", "drain-2"):
        _enqueue(store, factory, "drain", key)

    now = time.time() + 1
    claims = [store.claim(worker_id=f"w{index}", lease_seconds=60, now=now) for index in range(2)]

    assert all(claim is not None for claim in claims)


class _Bus:
    def __init__(self) -> None:
        self.events: list[tuple[str, str | None, dict]] = []

    def publish(self, topic, *, key=None, data=None) -> None:
        self.events.append((topic, key, dict(data or {})))

    def states(self) -> list[tuple[str, str]]:
        return [(event[2]["state"], event[2]["operation"]) for event in self.events]


def test_each_state_write_publishes_one_jobs_event_after_commit(tmp_path) -> None:
    bus = _Bus()
    store, factory = _store(tmp_path, live=bus)

    with factory() as session:
        handle = store.enqueue(
            session,
            operation="work",
            payload={},
            idempotency_key="k1",
            max_attempts=3,
            request_id=None,
        )
        assert bus.events == []  # nothing before the commit
        session.commit()
    assert bus.states() == [("pending", "work")]
    assert bus.events[0][:2] == ("jobs", handle.id)

    claim = store.claim(worker_id="w", lease_seconds=60)
    assert claim is not None
    assert bus.states()[-1] == ("running", "work")

    with store.acquire_boundary() as session:
        plan = store.prepare_checkpoint(
            session,
            claim,
            key="done",
            payload={},
            max_bytes=1024,
            kind="terminal",
            outcome="succeeded",
        )
        store.commit_checkpoint(session, claim, plan, lease_seconds=60)
    assert bus.states()[-1] == ("succeeded", "work")

    _enqueue(store, factory, "failing", "k2")
    failing = store.claim(worker_id="w", lease_seconds=60)
    assert failing is not None
    assert store.fail(failing, RuntimeError("x"), retry_delay_seconds=0, force_terminal=True) == (
        "failed"
    )
    assert bus.states()[-1] == ("failed", "failing")

    _enqueue(store, factory, "waiting", "k3")
    waiting = [e for e in bus.events if e[2]["operation"] == "waiting"][0][1]
    store.cancel(waiting)
    assert bus.states()[-1] == ("cancelled", "waiting")

    assert [state for state, _ in bus.states()] == [
        "pending",
        "running",
        "succeeded",
        "pending",
        "running",
        "failed",
        "pending",
        "cancelled",
    ]


def test_a_rolled_back_write_publishes_nothing(tmp_path) -> None:
    bus = _Bus()
    store, factory = _store(tmp_path, live=bus)

    with factory() as session:
        store.enqueue(
            session,
            operation="work",
            payload={},
            idempotency_key="k1",
            max_attempts=3,
            request_id=None,
        )
        session.rollback()
    with pytest.raises(RuntimeError, match="boom"):
        with store.acquire_boundary() as session:
            store.enqueue(
                session,
                operation="work",
                payload={},
                idempotency_key="k2",
                max_attempts=3,
                request_id=None,
            )
            raise RuntimeError("boom")

    assert bus.events == []
