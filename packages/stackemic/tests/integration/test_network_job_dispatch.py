from __future__ import annotations

import json
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import sessionmaker
from stackemic.mesh.admission import MAX_REQUIREMENTS_DEPTH, validate_requirements
from stackemic.mesh.schema import JOB_DISPATCH_TABLE, network_schema_tables
from stackemic.runtime.jobs.context import JobIdempotencyConflict
from stackemic.runtime.network.dispatch import QUEUED_CHANGED_KEY, DispatchStore

A, B = "a" * 64, "b" * 64
ORIGIN = "0" * 64
OPS = frozenset({"mod.Cls:run"})
# A runner always sends its own node queue next to the queues it is configured with.
QUEUE_SETS = (("runner",), ("runner", f"node:{A}"))


@pytest.fixture
def store(tmp_path: Path):
    engine = create_engine(f"sqlite:///{tmp_path / 'dispatch.db'}")
    for table in network_schema_tables():
        table.create(engine)
    factory = sessionmaker(bind=engine)
    dispatch = DispatchStore(
        engine=engine,
        session_factory=factory,
        application="app",
        node_id=ORIGIN,
        claim_lease_seconds=10.0,
        sqlite_busy_timeout_seconds=0.5,
    )
    yield dispatch, factory
    engine.dispose()


@pytest.fixture(params=QUEUE_SETS, ids=["one-queue", "two-queues"])
def queues(request):
    return list(request.param)


def enqueue(
    dispatch,
    factory,
    key="k1",
    *,
    queue="runner",
    payload=None,
    now=100.0,
    attempts=2,
    requirements=None,
    place_in=None,
    operation="mod.Cls:run",
    priority=None,
):
    extra = {} if priority is None else {"priority_seconds": priority}
    with factory() as session:
        handle = dispatch.enqueue(
            session,
            operation=operation,
            payload=payload or {"n": 1},
            idempotency_key=key,
            queue=queue,
            max_attempts=attempts,
            request_id="req",
            requirements=requirements or {},
            placement_timeout_seconds=place_in,
            now=now,
            **extra,
        )
        session.commit()
    return handle


def enqueue_many(dispatch, factory, count, *, prefix, start=100.0, requirements=None):
    """Enqueue ``count`` jobs in one transaction, one second apart."""

    with factory() as session:
        handles = [
            dispatch.enqueue(
                session,
                operation="mod.Cls:run",
                payload={"n": index},
                idempotency_key=f"{prefix}{index}",
                queue="runner",
                max_attempts=2,
                request_id=None,
                requirements=requirements or {},
                placement_timeout_seconds=None,
                now=start + index,
            )
            for index in range(count)
        ]
        session.commit()
    return handles


def offered_ids(dispatch, labels=frozenset(), skip=frozenset(), queues=("runner",)):
    offers = dispatch.offers(
        operations=OPS, queues=list(queues), labels=frozenset(labels), skip=skip
    )
    return [offer["dispatch_id"] for offer in offers]


def claim_job(dispatch, dispatch_id, *, revision=0, caller=A, labels=frozenset(), now=200.0):
    return dispatch.claim(
        operations=OPS,
        caller=caller,
        dispatch_id=dispatch_id,
        revision=revision,
        queues=["runner", "other"],
        labels=labels,
        now=now,
    )


def stored_row(factory, dispatch_id):
    with factory() as session:
        statement = select(JOB_DISPATCH_TABLE).where(JOB_DISPATCH_TABLE.c.id == dispatch_id)
        return dict(session.execute(statement).mappings().one())


def take(dispatch, *, caller, queues, labels=frozenset(), tenant=None, now=None, skip=frozenset()):
    """Claim the first offer the runner sees, like a runner that admits every job."""

    offers = dispatch.offers(operations=OPS, queues=queues, labels=labels, skip=skip, tenant=tenant)
    for offer in offers:
        claimed = dispatch.claim(
            operations=OPS,
            caller=caller,
            dispatch_id=offer["dispatch_id"],
            revision=offer["revision"],
            queues=queues,
            labels=labels,
            tenant=tenant,
            now=now,
        )
        if claimed is not None:
            return claimed
    return None


def test_enqueue_is_idempotent_and_rejects_changed_work(store):
    dispatch, factory = store
    first = enqueue(dispatch, factory)
    assert first.state == "pending" and first.node_id is None
    assert enqueue(dispatch, factory).id == first.id
    with pytest.raises(JobIdempotencyConflict):
        enqueue(dispatch, factory, payload={"n": 2})


def test_enqueue_stores_requirements_and_place_by(store):
    dispatch, factory = store
    plain = enqueue(dispatch, factory, "plain")
    placed = enqueue(
        dispatch,
        factory,
        "placed",
        requirements={"labels": ["gpu"], "cpu": 4},
        place_in=30.0,
        now=100.0,
    )
    with factory() as session:
        rows = {
            row["id"]: row for row in session.execute(select(JOB_DISPATCH_TABLE)).mappings().all()
        }
    assert rows[plain.id]["requirements"] == "{}" and rows[plain.id]["place_by"] is None
    assert json.loads(rows[placed.id]["requirements"]) == {"cpu": 4, "labels": ["gpu"]}
    assert rows[placed.id]["place_by"] == 130.0
    # Requirements are not part of the work: a repeat with other requirements returns the row.
    again = enqueue(dispatch, factory, "placed", requirements={"labels": ["arm"]}, place_in=5.0)
    assert again.id == placed.id


def test_claim_order_and_queue_filter(store):
    dispatch, factory = store
    late = enqueue(dispatch, factory, "late", now=200.0)
    early = enqueue(dispatch, factory, "early", now=100.0)
    other = enqueue(dispatch, factory, "other", queue="gpu", now=50.0)
    nothing = frozenset()
    assert dispatch.offers(operations=OPS, queues=["nope"], labels=nothing, skip=nothing) == []
    runner_ids = [
        offer["dispatch_id"]
        for offer in dispatch.offers(
            operations=OPS, queues=["runner"], labels=nothing, skip=nothing
        )
    ]
    assert runner_ids == [early.id, late.id]
    both = dispatch.offers(operations=OPS, queues=["gpu", "runner"], labels=nothing, skip=nothing)
    assert [offer["dispatch_id"] for offer in both] == [other.id, early.id, late.id]
    assert both[0]["queue"] == "gpu" and both[0]["requirements"] == {}
    assert "payload" not in both[0]
    first = take(dispatch, caller=A, queues=["runner"], now=300.0)
    second = take(dispatch, caller=A, queues=["runner"], now=300.0)
    assert (first["dispatch_id"], second["dispatch_id"]) == (early.id, late.id)
    assert first["generation"] == 1 and first["payload"] == '{"n":1}'
    assert take(dispatch, caller=A, queues=["runner"], now=300.0) is None
    assert take(dispatch, caller=B, queues=["gpu", "runner"], now=300.0)["dispatch_id"] == other.id
    status = dispatch.get(early.id)
    assert status.state == "pending" and status.node_id == A and status.attempt == 1


def test_offers_skip_ids_and_jobs_whose_labels_the_runner_lacks(store, queues):
    dispatch, factory = store
    plain = enqueue(dispatch, factory, "plain", now=100.0)
    gpu = enqueue(dispatch, factory, "gpu", requirements={"labels": ["gpu"]}, now=101.0)
    both = enqueue(
        dispatch, factory, "both", requirements={"labels": ["gpu", "linux"], "cpu": 2}, now=102.0
    )

    def ids(labels, skip=frozenset()):
        return offered_ids(dispatch, labels=labels, skip=skip, queues=queues)

    assert ids([]) == [plain.id]
    assert ids(["gpu"]) == [plain.id, gpu.id]
    assert ids(["gpu", "linux", "arm"]) == [plain.id, gpu.id, both.id]
    assert ids(["gpu", "linux"], skip=frozenset({(plain.id, 0), (gpu.id, 0)})) == [both.id]
    offer = dispatch.offers(
        operations=OPS, queues=queues, labels=frozenset({"gpu", "linux"}), skip=frozenset()
    )[2]
    assert offer["requirements"] == {"cpu": 2, "labels": ["gpu", "linux"]}


def test_offers_stop_at_the_offer_limit(store, queues):
    from stackemic.runtime.network.dispatch import OFFER_LIMIT

    dispatch, factory = store
    handles = enqueue_many(dispatch, factory, 2 * OFFER_LIMIT + 3, prefix="k")
    assert OFFER_LIMIT == 8
    assert offered_ids(dispatch, queues=queues) == [h.id for h in handles[:OFFER_LIMIT]]
    skipped = frozenset((h.id, 0) for h in handles[:OFFER_LIMIT])
    assert offered_ids(dispatch, skip=skipped, queues=queues) == [
        h.id for h in handles[OFFER_LIMIT : 2 * OFFER_LIMIT]
    ]


@pytest.mark.parametrize("ahead", [64, 300])
def test_jobs_that_need_a_missing_label_never_hide_a_plain_job(store, ahead):
    dispatch, factory = store
    enqueue_many(dispatch, factory, ahead, prefix="gpu", requirements={"labels": ["gpu"]})
    plain = enqueue(dispatch, factory, "plain", now=1000.0)
    assert offered_ids(dispatch) == [plain.id]


@pytest.mark.parametrize("ahead", [64, 1024])
def test_skipped_jobs_never_hide_a_job_behind_them(store, ahead, queues):
    dispatch, factory = store
    skipped = enqueue_many(dispatch, factory, ahead, prefix="skip")
    wanted = enqueue(dispatch, factory, "wanted", now=5000.0)
    skip = frozenset((h.id, 0) for h in skipped)
    assert offered_ids(dispatch, skip=skip, queues=queues) == [wanted.id]


def test_a_skip_pair_of_an_old_revision_does_not_hide_the_job(store, queues):
    dispatch, factory = store
    handle = enqueue(dispatch, factory)
    assert offered_ids(dispatch, skip=frozenset({(handle.id, 0)}), queues=queues) == []
    assert dispatch.move(handle.id, queue="runner", now=150.0).moved is True
    offers = dispatch.offers(
        operations=OPS, queues=queues, labels=frozenset(), skip=frozenset({(handle.id, 0)})
    )
    assert [(offer["dispatch_id"], offer["revision"]) for offer in offers] == [(handle.id, 1)]
    assert offered_ids(dispatch, skip=frozenset({(handle.id, 1)}), queues=queues) == []


def test_requirements_at_the_allowed_depth_do_not_break_the_offers(store):
    dispatch, factory = store

    def nested(levels):
        value = 1
        for _ in range(levels - 1):
            value = [value]
        return {"deep": value}

    deepest = validate_requirements(nested(MAX_REQUIREMENTS_DEPTH))
    deep = enqueue(dispatch, factory, "deep", requirements=deepest, now=100.0)
    plain = enqueue(dispatch, factory, "plain", now=101.0)
    # SQLite cannot read JSON nested deeper than 1000 levels, so such a job is never stored.
    with pytest.raises(ValueError, match="nested at most"):
        enqueue(
            dispatch,
            factory,
            "too-deep",
            requirements=validate_requirements(nested(1100)),
            now=102.0,
        )
    assert offered_ids(dispatch) == [deep.id, plain.id]


def test_offers_need_every_label_and_keep_their_order(store):
    dispatch, factory = store
    empty = enqueue(dispatch, factory, "empty", requirements={"labels": []}, now=100.0)
    two = enqueue(dispatch, factory, "two", requirements={"labels": ["gpu", "linux"]}, now=101.0)
    one = enqueue(dispatch, factory, "one", requirements={"labels": ["gpu"]}, now=102.0)
    plain = enqueue(dispatch, factory, "plain", requirements={"cpu": 2}, now=103.0)
    assert offered_ids(dispatch) == [empty.id, plain.id]
    assert offered_ids(dispatch, {"gpu"}) == [empty.id, one.id, plain.id]
    assert offered_ids(dispatch, {"linux"}) == [empty.id, plain.id]
    assert offered_ids(dispatch, {"linux", "gpu"}) == [empty.id, two.id, one.id, plain.id]
    assert claim_job(dispatch, two.id, labels=frozenset({"gpu"})) is None
    assert claim_job(dispatch, empty.id) is not None


def test_an_offer_carries_its_revision_and_priority(store):
    dispatch, factory = store
    handle = enqueue(dispatch, factory, priority=30.0)
    offers = dispatch.offers(
        operations=OPS, queues=["runner"], labels=frozenset(), skip=frozenset()
    )
    assert offers == [
        {
            "dispatch_id": handle.id,
            "revision": 0,
            "operation": "mod.Cls:run",
            "queue": "runner",
            "requirements": {},
            "created_at": 100.0,
            "priority_seconds": 30.0,
        }
    ]


def test_a_claim_of_a_taken_or_unmatched_job_is_none(store):
    dispatch, factory = store
    gpu = enqueue(dispatch, factory, "gpu", requirements={"labels": ["gpu"]}, now=100.0)
    other = enqueue(dispatch, factory, "other", queue="other", now=101.0)

    def claim(dispatch_id, **kwargs):
        values = {
            "caller": A,
            "queues": ["runner"],
            "labels": frozenset(),
            "revision": 0,
            "now": 200.0,
        }
        values.update(kwargs)
        return dispatch.claim(operations=OPS, dispatch_id=dispatch_id, **values)

    assert claim("missing") is None
    assert claim(gpu.id) is None  # the runner lacks the label
    assert claim(other.id) is None  # the runner does not serve the queue
    assert claim(gpu.id, labels=frozenset({"gpu"}), tenant="x") is None  # another tenant
    won = claim(gpu.id, labels=frozenset({"gpu"}))
    assert won["dispatch_id"] == gpu.id and won["generation"] == 1
    assert claim(gpu.id, labels=frozenset({"gpu"}), caller=B) is None  # already taken


def test_concurrent_claims_give_one_winner(store):
    dispatch, factory = store
    handle = enqueue(dispatch, factory)
    results: list[object] = []
    barrier = threading.Barrier(2)

    def worker(node: str) -> None:
        barrier.wait()
        results.append(
            dispatch.claim(
                operations=OPS,
                caller=node,
                dispatch_id=handle.id,
                revision=0,
                queues=["runner"],
                labels=frozenset(),
                now=200.0,
            )
        )

    threads = [threading.Thread(target=worker, args=(node,)) for node in (A, B)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(result is not None for result in results) == [False, True]


def test_report_transitions_and_stale_report_ignored(store):
    dispatch, factory = store
    handle = enqueue(dispatch, factory)
    claim = take(dispatch, caller=A, queues=["runner"], now=200.0)
    assert (
        dispatch.report(caller=B, dispatch_id=handle.id, generation=1, state="running", now=201.0)
        is False
    )
    assert (
        dispatch.report(caller=A, dispatch_id=handle.id, generation=9, state="running", now=201.0)
        is False
    )
    assert (
        dispatch.report(caller=A, dispatch_id=handle.id, generation=1, state="running", now=201.0)
        is True
    )
    assert dispatch.get(handle.id).state == "running"
    assert (
        dispatch.report(caller=A, dispatch_id=handle.id, generation=1, state="claimed", now=202.0)
        is True
    )
    assert dispatch.get(handle.id).state == "running"
    assert (
        dispatch.report(
            caller=A,
            dispatch_id=handle.id,
            generation=1,
            state="failed",
            error_type="Boom",
            error_message="x",
            now=203.0,
        )
        is True
    )
    status = dispatch.get(handle.id)
    assert (status.state, status.last_error_type, status.completed_at) == ("failed", "Boom", 203.0)
    assert (
        dispatch.report(caller=A, dispatch_id=handle.id, generation=1, state="succeeded", now=204.0)
        is False
    )
    with pytest.raises(ValueError):
        dispatch.report(caller=A, dispatch_id=handle.id, generation=1, state="queued")
    assert claim["generation"] == 1


def test_renew_lists_stale_and_cancel(store):
    dispatch, factory = store
    live = enqueue(dispatch, factory, "live")
    cancelled = enqueue(dispatch, factory, "cancelled")
    take(dispatch, caller=A, queues=["runner"], now=200.0)
    take(dispatch, caller=A, queues=["runner"], now=200.0)
    dispatch.cancel(cancelled.id, reason="stop", now=210.0)
    answer = dispatch.renew(
        caller=A,
        items=[(live.id, 1), (cancelled.id, 1), ("missing", 1), (live.id, 7)],
        now=220.0,
    )
    assert answer["cancel"] == [cancelled.id]
    assert sorted(answer["stale"]) == sorted(["missing", live.id])
    assert dispatch.renew(caller=B, items=[(live.id, 1)], now=221.0) == {
        "stale": [live.id],
        "cancel": [],
    }


def test_expiry_requeues_then_fails_with_node_lost(store):
    dispatch, factory = store
    handle = enqueue(dispatch, factory, attempts=2)
    take(dispatch, caller=A, queues=["runner"], now=200.0)
    assert dispatch.expire(now=205.0) == 0
    assert dispatch.expire(now=211.0) == 1
    assert dispatch.get(handle.id).node_id is None
    assert (
        dispatch.report(caller=A, dispatch_id=handle.id, generation=1, state="running", now=212.0)
        is False
    )
    second = take(dispatch, caller=B, queues=["runner"], now=220.0)
    assert second["generation"] == 2
    assert dispatch.expire(now=231.0) == 1
    status = dispatch.get(handle.id)
    assert (status.state, status.last_error_type) == ("failed", "NodeLost")


def test_cancel_in_each_state(store):
    dispatch, factory = store
    queued = enqueue(dispatch, factory, "q")
    claimed = enqueue(dispatch, factory, "c")
    done = enqueue(dispatch, factory, "d")
    assert dispatch.cancel("missing") is None
    assert dispatch.cancel(queued.id, reason="no", now=150.0).state == "cancelled"
    take(dispatch, caller=A, queues=["runner"], now=200.0)
    take(dispatch, caller=A, queues=["runner"], now=200.0)
    status = dispatch.cancel(claimed.id, reason="stop", now=201.0)
    assert status.state == "pending" and status.cancel_requested_at == 201.0
    dispatch.report(caller=A, dispatch_id=done.id, generation=1, state="succeeded", now=202.0)
    assert dispatch.cancel(done.id, now=203.0).state == "succeeded"
    with factory() as session:
        inside = dispatch.cancel(claimed.id, reason="again", session=session, now=204.0)
        assert inside.cancel_requested_at == 201.0


def test_a_terminal_report_stores_the_result_and_names_the_origin(store):
    dispatch, factory = store
    handle = enqueue(dispatch, factory)
    assert handle.origin_node == ORIGIN
    assert dispatch.get(handle.id).result is None
    take(dispatch, caller=A, queues=["runner"], now=200.0)
    assert dispatch.report(
        caller=A,
        dispatch_id=handle.id,
        generation=1,
        state="running",
        result='{"early":1}',
        now=201.0,
    )
    assert dispatch.get(handle.id).result is None
    assert dispatch.report(
        caller=A,
        dispatch_id=handle.id,
        generation=1,
        state="succeeded",
        result='{"image":"abc"}',
        now=202.0,
    )
    status = dispatch.get(handle.id)
    assert status.result == {"image": "abc"}
    assert status.origin_node == ORIGIN
    duplicate = enqueue(dispatch, factory)
    assert duplicate.origin_node == ORIGIN


def test_status_mapping(store):
    dispatch, factory = store
    handle = enqueue(dispatch, factory)
    assert dispatch.get(handle.id).state == "pending"
    take(dispatch, caller=A, queues=["runner"], now=200.0)
    assert dispatch.get(handle.id).state == "pending"
    dispatch.report(caller=A, dispatch_id=handle.id, generation=1, state="running", now=201.0)
    status = dispatch.get(handle.id)
    assert (status.state, status.started_at, status.checkpoint_sequence) == ("running", 201.0, 0)


def test_a_runner_bound_to_a_tenant_claims_only_the_jobs_of_its_tenant(store):
    """A routed job carries the tenant of the request that enqueued it, payload included."""

    from stackemic.core.identity.tenancy import tenant_scope

    dispatch, factory = store
    with tenant_scope("a"):
        job_a = enqueue(dispatch, factory, "ka", now=100.0)
    with tenant_scope("b"):
        job_b = enqueue(dispatch, factory, "kb", now=101.0)
    platform = enqueue(dispatch, factory, "kp", now=102.0)
    nothing = frozenset()
    assert (
        dispatch.offers(operations=OPS, queues=["runner"], labels=nothing, skip=nothing, tenant="c")
        == []
    )
    assert (
        dispatch.claim(
            operations=OPS,
            caller=B,
            dispatch_id=job_a.id,
            revision=0,
            queues=["runner"],
            labels=nothing,
            tenant="b",
            now=200.0,
        )
        is None
    )
    offers = dispatch.offers(
        operations=OPS, queues=["runner"], labels=nothing, skip=nothing, tenant="b"
    )
    assert [offer["dispatch_id"] for offer in offers] == [job_b.id]
    assert take(dispatch, caller=B, queues=["runner"], tenant="b", now=200.0)["dispatch_id"] == (
        job_b.id
    )
    assert take(dispatch, caller=B, queues=["runner"], tenant="b", now=200.0) is None
    # A runner without a tenant serves every tenant, and the jobs of no tenant.
    first = take(dispatch, caller=A, queues=["runner"], now=200.0)
    second = take(dispatch, caller=A, queues=["runner"], now=200.0)
    assert {first["dispatch_id"], second["dispatch_id"]} == {job_a.id, platform.id}


def test_expiry_fails_queued_jobs_past_place_by_as_unplaceable(store):
    dispatch, factory = store
    late = enqueue(dispatch, factory, "late", place_in=10.0, now=100.0)
    open_ended = enqueue(dispatch, factory, "open", now=100.0)
    claimed = enqueue(dispatch, factory, "claimed", place_in=10.0, now=100.0)
    assert dispatch.claim(
        operations=OPS,
        caller=A,
        dispatch_id=claimed.id,
        revision=0,
        queues=["runner"],
        labels=frozenset(),
        now=105.0,
    )
    assert dispatch.expire(now=109.0) == 0
    assert dispatch.expire(now=111.0) == 1
    status = dispatch.get(late.id)
    assert (status.state, status.last_error_type) == ("failed", "Unplaceable")
    assert status.last_error_message == "No runner admitted the job before its placement deadline."
    assert status.completed_at == 111.0
    assert dispatch.get(open_ended.id).state == "pending"
    assert dispatch.get(claimed.id).state == "pending" and dispatch.get(claimed.id).node_id == A
    assert dispatch.expire(now=112.0) == 0
    assert (
        dispatch.offers(operations=OPS, queues=["runner"], labels=frozenset(), skip=frozenset())[0][
            "dispatch_id"
        ]
        == open_ended.id
    )


def test_a_report_stores_a_bounded_error_type(store):
    dispatch, factory = store
    handle = enqueue(dispatch, factory)
    take(dispatch, caller=A, queues=["runner"], now=200.0)
    assert dispatch.report(
        caller=A,
        dispatch_id=handle.id,
        generation=1,
        state="failed",
        error_type="E" * 10_000,
        error_message="m" * 10_000,
        now=201.0,
    )
    status = dispatch.get(handle.id)
    assert (len(status.last_error_type), len(status.last_error_message)) == (255, 2048)


def test_offers_and_claims_cover_only_the_operations_of_the_runner(store):
    dispatch, factory = store
    old = enqueue(dispatch, factory, "old", now=100.0)
    new = enqueue(dispatch, factory, "new", now=101.0, operation="mod.Cls:added")
    nothing = frozenset()
    queues = ["runner"]

    def offered(operations):
        return [
            offer["dispatch_id"]
            for offer in dispatch.offers(
                operations=operations, queues=queues, labels=nothing, skip=nothing
            )
        ]

    assert offered(OPS) == [old.id]
    assert offered(frozenset({"mod.Cls:added"})) == [new.id]
    assert offered(OPS | {"mod.Cls:added"}) == [old.id, new.id]
    assert offered(frozenset()) == []
    assert (
        dispatch.claim(
            operations=OPS,
            caller=A,
            dispatch_id=new.id,
            revision=0,
            queues=queues,
            labels=nothing,
        )
        is None
    )
    claimed = dispatch.claim(
        operations=OPS | {"mod.Cls:added"},
        caller=A,
        dispatch_id=new.id,
        revision=0,
        queues=queues,
        labels=nothing,
    )
    assert claimed is not None and claimed["operation"] == "mod.Cls:added"


def committed_signals(factory):
    """The queued-change signal of each commit: ``True`` when a job became claimable."""

    signals: list[bool] = []

    def after_commit(session):
        if QUEUED_CHANGED_KEY in session.info:
            signals.append(session.info.pop(QUEUED_CHANGED_KEY))

    event.listen(factory, "after_commit", after_commit)
    return signals


def test_each_commit_that_changes_the_queued_rows_signals_whether_a_job_became_claimable(store):
    dispatch, factory = store
    signals = committed_signals(factory)
    first = enqueue(dispatch, factory, "first", attempts=2, now=100.0)
    enqueue(dispatch, factory, "first", attempts=2, now=100.0)  # the same key adds no job
    assert signals == [True]
    assert take(dispatch, caller=A, queues=["runner"], now=200.0)["dispatch_id"] == first.id
    assert signals == [True, False]
    assert take(dispatch, caller=A, queues=["runner"], now=200.0) is None
    dispatch.renew(caller=A, items=[(first.id, 1)], now=201.0)
    dispatch.report(caller=A, dispatch_id=first.id, generation=1, state="running", now=202.0)
    assert dispatch.expire(now=205.0) == 0
    assert signals == [True, False]
    # The claim expires and the job is queued again: it is claimable again.
    assert dispatch.expire(now=300.0) == 1
    assert signals == [True, False, True]
    assert dispatch.cancel(first.id, now=301.0).state == "cancelled"
    assert signals == [True, False, True, False]
    assert dispatch.cancel(first.id, now=302.0).state == "cancelled"
    lost = enqueue(dispatch, factory, "lost", attempts=1, now=400.0)
    take(dispatch, caller=B, queues=["runner"], now=400.0)
    assert dispatch.cancel(lost.id, now=401.0).state == "pending"
    # A claim that expires after its last attempt fails: no job became claimable.
    assert dispatch.expire(now=500.0) == 1
    assert signals == [True, False, True, False, True, False]
    late = enqueue(dispatch, factory, "late", place_in=10.0, now=600.0)
    assert dispatch.expire(now=611.0) == 1
    assert dispatch.get(late.id).last_error_type == "Unplaceable"
    assert signals == [True, False, True, False, True, False, True, False]


@pytest.mark.parametrize("expired_at", [120.0, 200.0])
def test_a_job_claimed_before_its_placement_deadline_is_queued_again(store, expired_at):
    dispatch, factory = store
    handle = enqueue(dispatch, factory, place_in=10.0, now=100.0)
    assert claim_job(dispatch, handle.id, now=105.0) is not None
    assert stored_row(factory, handle.id)["place_by"] is None
    assert dispatch.expire(now=expired_at) == 1
    assert dispatch.expire(now=expired_at + 100.0) == 0
    row = stored_row(factory, handle.id)
    assert (row["state"], row["last_error_type"]) == ("queued", None)
    assert offered_ids(dispatch) == [handle.id]
    assert claim_job(dispatch, handle.id, caller=B, now=400.0)["generation"] == 2


def test_move_changes_the_routing_of_a_queued_job_and_keeps_its_identity(store):
    dispatch, factory = store
    handle = enqueue(dispatch, factory, place_in=10.0, now=100.0)
    before = stored_row(factory, handle.id)
    result = dispatch.move(
        handle.id,
        queue="other",
        payload={"n": 2},
        requirements={"labels": ["gpu"]},
        placement_timeout_seconds=30.0,
        priority_seconds=40.0,
        now=150.0,
    )
    assert result.moved is True
    assert (result.status.id, result.status.state) == (handle.id, "pending")
    assert result.status.idempotency_key == "k1"
    assert stored_row(factory, handle.id) == {
        **before,
        "queue": "other",
        "payload": '{"n":2}',
        "requirements": '{"labels":["gpu"]}',
        "place_by": 180.0,
        "offer_at": 60.0,
        "revision": 1,
        "updated_at": 150.0,
    }


def test_move_keeps_each_value_that_is_not_given(store):
    dispatch, factory = store
    handle = enqueue(
        dispatch, factory, requirements={"labels": ["gpu"]}, place_in=10.0, priority=5.0
    )
    before = stored_row(factory, handle.id)
    assert dispatch.move(handle.id, queue="other", now=105.0).moved is True
    assert stored_row(factory, handle.id) == {
        **before,
        "queue": "other",
        "revision": 1,
        "updated_at": 105.0,
    }


@pytest.mark.parametrize("state", ["claimed", "running", "succeeded", "failed", "cancelled"])
def test_move_leaves_a_job_that_is_not_queued_unchanged(store, state):
    dispatch, factory = store
    handle = enqueue(dispatch, factory)
    if state == "cancelled":
        dispatch.cancel(handle.id, now=150.0)
    else:
        assert claim_job(dispatch, handle.id) is not None
        if state != "claimed":
            assert dispatch.report(
                caller=A, dispatch_id=handle.id, generation=1, state=state, now=201.0
            )
    before = stored_row(factory, handle.id)
    signals = committed_signals(factory)
    result = dispatch.move(
        handle.id,
        queue="other",
        payload={"n": 2},
        requirements={"labels": ["gpu"]},
        placement_timeout_seconds=30.0,
        priority_seconds=40.0,
        now=300.0,
    )
    assert result.moved is False
    assert result.status == dispatch.get(handle.id)
    assert stored_row(factory, handle.id) == before
    assert before["cancel_requested_at"] == (150.0 if state == "cancelled" else None)
    assert signals == []


def test_move_of_an_unknown_job_or_of_another_application_is_none(store):
    dispatch, factory = store
    handle = enqueue(dispatch, factory)
    other = DispatchStore(
        engine=factory.kw["bind"],
        session_factory=factory,
        application="other-app",
        node_id=ORIGIN,
        claim_lease_seconds=10.0,
    )
    before = stored_row(factory, handle.id)
    assert dispatch.move("missing", queue="other") is None
    assert other.move(handle.id, queue="other") is None
    assert stored_row(factory, handle.id) == before


def test_each_move_counts_the_revision_up_and_only_the_new_revision_claims(store):
    dispatch, factory = store
    handle = enqueue(dispatch, factory)
    for revision, queue in ((1, "other"), (2, "runner")):
        assert dispatch.move(handle.id, queue=queue).moved is True
        assert stored_row(factory, handle.id)["revision"] == revision
    before = stored_row(factory, handle.id)
    assert claim_job(dispatch, handle.id, revision=0) is None
    assert claim_job(dispatch, handle.id, revision=1) is None
    assert claim_job(dispatch, handle.id, revision=3) is None
    assert stored_row(factory, handle.id) == before
    assert claim_job(dispatch, handle.id, revision=2)["dispatch_id"] == handle.id


def test_a_requeued_job_moves_and_a_new_placement_timeout_applies(store):
    dispatch, factory = store
    handle = enqueue(dispatch, factory, place_in=10.0, now=100.0)
    assert claim_job(dispatch, handle.id, now=105.0) is not None
    assert dispatch.expire(now=120.0) == 1
    result = dispatch.move(handle.id, queue="other", placement_timeout_seconds=30.0, now=200.0)
    assert result.moved is True
    assert stored_row(factory, handle.id)["place_by"] == 230.0
    assert dispatch.expire(now=229.0) == 0
    assert dispatch.expire(now=231.0) == 1
    assert dispatch.get(handle.id).last_error_type == "Unplaceable"


def test_after_a_move_the_key_stays_bound_to_the_original_payload(store):
    dispatch, factory = store
    handle = enqueue(dispatch, factory, payload={"n": 1})
    assert dispatch.move(handle.id, queue="other", payload={"n": 2}).moved is True
    assert enqueue(dispatch, factory, payload={"n": 1}).id == handle.id
    with pytest.raises(JobIdempotencyConflict):
        enqueue(dispatch, factory, payload={"n": 2})
    assert claim_job(dispatch, handle.id, revision=1)["payload"] == '{"n":2}'


def test_move_in_a_caller_transaction_follows_its_rollback_and_commit(store):
    dispatch, factory = store
    handle = enqueue(dispatch, factory)
    before = stored_row(factory, handle.id)
    signals = committed_signals(factory)
    with factory() as session:
        assert dispatch.move(handle.id, queue="other", session=session).moved is True
        assert stored_row(factory, handle.id) == before
        session.rollback()
    assert stored_row(factory, handle.id) == before
    assert signals == []
    with factory() as session:
        assert dispatch.move(handle.id, queue="other", session=session).moved is True
        assert signals == []
        session.commit()
    assert signals == [True]
    assert stored_row(factory, handle.id)["queue"] == "other"


def test_a_move_in_its_own_transaction_signals_new_work(store):
    dispatch, factory = store
    handle = enqueue(dispatch, factory)
    signals = committed_signals(factory)
    assert dispatch.move(handle.id, queue="other").moved is True
    assert signals == [True]


def test_a_concurrent_move_and_claim_have_exactly_one_winner(store):
    dispatch, factory = store

    def together(barrier, call):
        barrier.wait()
        return call()

    with ThreadPoolExecutor(max_workers=2) as pool:
        for attempt in range(60):
            handle = enqueue(dispatch, factory, f"race-{attempt}")
            barrier = threading.Barrier(2)
            calls = [
                lambda: dispatch.move(handle.id, queue="other"),
                lambda: claim_job(dispatch, handle.id),
            ]
            if attempt % 2:
                calls.reverse()
            futures = [pool.submit(together, barrier, call) for call in calls]
            results = [future.result(timeout=10.0) for future in futures]
            if attempt % 2:
                results.reverse()
            moved, claimed = results
            assert moved.moved is (claimed is None)
            row = stored_row(factory, handle.id)
            assert row["state"] == ("queued" if moved.moved else "claimed")
            assert row["cancel_requested_at"] is None


def test_priority_puts_a_job_ahead_of_older_jobs_within_its_lead(store):
    dispatch, factory = store
    old = enqueue(dispatch, factory, "old", now=100.0)
    middle = enqueue(dispatch, factory, "middle", now=150.0)
    urgent = enqueue(dispatch, factory, "urgent", now=200.0, priority=60.0)
    late = enqueue(dispatch, factory, "late", now=120.0, priority=-100.0)
    # The offer times are 100, 140, 150 and 220: the oldest job is older than the lead.
    assert offered_ids(dispatch) == [old.id, urgent.id, middle.id, late.id]


def test_equal_offer_times_of_one_priority_are_ordered_by_id(store):
    dispatch, factory = store
    handles = [
        enqueue(dispatch, factory, f"same-{index}", now=100.0, priority=10.0) for index in range(6)
    ]
    assert offered_ids(dispatch) == sorted(handle.id for handle in handles)
    first = enqueue(dispatch, factory, "first", now=99.0, priority=10.0)
    assert offered_ids(dispatch)[0] == first.id


def test_move_changes_the_priority_and_keeps_it_when_not_given(store):
    dispatch, factory = store
    old = enqueue(dispatch, factory, "old", now=100.0)
    new = enqueue(dispatch, factory, "new", now=200.0)
    assert dispatch.move(new.id, queue="runner", priority_seconds=150.0).moved is True
    assert offered_ids(dispatch) == [new.id, old.id]
    assert dispatch.move(new.id, queue="runner").moved is True
    assert stored_row(factory, new.id)["offer_at"] == 50.0
    assert offered_ids(dispatch) == [new.id, old.id]
    assert dispatch.move(new.id, queue="runner", priority_seconds=0.0).moved is True
    assert stored_row(factory, new.id)["offer_at"] == 200.0
    assert offered_ids(dispatch) == [old.id, new.id]
