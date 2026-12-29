from __future__ import annotations

import asyncio
import gc
import threading
import time
from asyncio import futures as asyncio_futures
from contextlib import asynccontextmanager
from types import SimpleNamespace

import anyio
import pytest
from stackemic.adapters.sdk import ApplicationLifespanCoordinator


@pytest.mark.asyncio
async def test_run_dispatches_foreign_callers_to_recorded_resource_loop() -> None:
    instance = SimpleNamespace(name="coordinator-run")
    primary = SimpleNamespace(router=SimpleNamespace(lifespan_context=None))
    coordinator = ApplicationLifespanCoordinator(instance, primary)
    resource_loop = asyncio.get_running_loop()
    coordinator.record_resource_loop(resource_loop)

    async def invoke_from_foreign_loop() -> asyncio.AbstractEventLoop:
        async def operation() -> asyncio.AbstractEventLoop:
            return asyncio.get_running_loop()

        return await coordinator.run(operation)

    result = await asyncio.to_thread(asyncio.run, invoke_from_foreign_loop())
    assert result is resource_loop


@pytest.mark.asyncio
async def test_run_rejects_closed_recorded_resource_loop() -> None:
    instance = SimpleNamespace(name="coordinator-closed")
    primary = SimpleNamespace(router=SimpleNamespace(lifespan_context=None))
    coordinator = ApplicationLifespanCoordinator(instance, primary)
    closed_loop = asyncio.new_event_loop()
    closed_loop.close()
    coordinator._resource_loop = closed_loop
    coordinator._resource_loop_closed = True

    with pytest.raises(RuntimeError, match="resource loop is unavailable"):
        await coordinator.run(asyncio.sleep)


@pytest.mark.asyncio
async def test_run_cancellation_waits_for_owner_cleanup() -> None:
    instance = SimpleNamespace(name="coordinator-run-cancel")
    primary = SimpleNamespace(router=SimpleNamespace(lifespan_context=None))
    coordinator = ApplicationLifespanCoordinator(instance, primary)
    coordinator.record_resource_loop(asyncio.get_running_loop())
    operation_started = threading.Event()
    cleanup_started = threading.Event()
    caller_done = threading.Event()
    cleanup_release = asyncio.Event()

    async def operation() -> None:
        operation_started.set()
        try:
            await asyncio.sleep(30)
        finally:
            cleanup_started.set()
            await cleanup_release.wait()

    async def foreign_caller() -> None:
        task = asyncio.create_task(coordinator.run(operation))
        await asyncio.to_thread(operation_started.wait)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        caller_done.set()

    thread = threading.Thread(target=lambda: asyncio.run(foreign_caller()))
    thread.start()
    assert await asyncio.to_thread(operation_started.wait)
    assert await asyncio.to_thread(cleanup_started.wait)
    assert not caller_done.is_set()
    cleanup_release.set()
    await asyncio.to_thread(thread.join)
    assert caller_done.is_set()


@pytest.mark.asyncio
async def test_borrowed_lease_waits_until_host_startup_ready() -> None:
    state = SimpleNamespace(lifespan_active=True)
    instance = SimpleNamespace(name="coordinator-host-gate", runtime_state=state)
    primary = SimpleNamespace(router=SimpleNamespace(lifespan_context=None))
    coordinator = ApplicationLifespanCoordinator(instance, primary)
    coordinator.begin_resource_start(asyncio.get_running_loop())
    entered = threading.Event()
    done = threading.Event()
    result: list[bool] = []

    async def borrow() -> None:
        entered.set()
        async with coordinator.lease():
            result.append(True)
        done.set()

    thread = threading.Thread(target=lambda: asyncio.run(borrow()))
    thread.start()
    assert await asyncio.to_thread(entered.wait)
    await asyncio.sleep(0.05)
    assert not done.is_set()
    coordinator.mark_resource_ready()
    await asyncio.to_thread(thread.join)
    assert result == [True]


@pytest.mark.asyncio
async def test_borrowed_lease_propagates_host_startup_failure() -> None:
    state = SimpleNamespace(lifespan_active=True)
    instance = SimpleNamespace(name="coordinator-host-failure", runtime_state=state)
    primary = SimpleNamespace(router=SimpleNamespace(lifespan_context=None))
    coordinator = ApplicationLifespanCoordinator(instance, primary)
    coordinator.begin_resource_start(asyncio.get_running_loop())
    error: list[BaseException] = []

    async def borrow() -> None:
        try:
            async with coordinator.lease():
                pass
        except BaseException as exc:
            error.append(exc)

    thread = threading.Thread(target=lambda: asyncio.run(borrow()))
    thread.start()
    await asyncio.sleep(0.05)
    coordinator.mark_resource_failed(RuntimeError("startup failed"))
    await asyncio.to_thread(thread.join)
    assert [str(exc) for exc in error] == ["startup failed"]


@pytest.mark.asyncio
async def test_overlapping_leases_close_task_owned_lifespan_without_scope_error() -> None:
    state = SimpleNamespace(lifespan_active=False, status="assembled")
    events: list[str] = []

    @asynccontextmanager
    async def lifespan(_app):
        async with anyio.create_task_group():
            state.lifespan_active = True
            state.status = "ready"
            events.append("enter")
            try:
                yield
            finally:
                events.append("exit")
                state.lifespan_active = False
                state.status = "assembled"

    instance = SimpleNamespace(name="coordinator-test", runtime_state=state)
    primary = SimpleNamespace(router=SimpleNamespace(lifespan_context=lifespan))
    coordinator = ApplicationLifespanCoordinator(instance, primary)
    first_ready = asyncio.Event()
    second_ready = asyncio.Event()
    release_first = asyncio.Event()
    release_second = asyncio.Event()

    async def hold_first() -> None:
        async with coordinator.lease():
            first_ready.set()
            await release_first.wait()

    async def hold_second() -> None:
        await first_ready.wait()
        async with coordinator.lease():
            second_ready.set()
            await release_second.wait()

    first_task = asyncio.create_task(hold_first())
    second_task = asyncio.create_task(hold_second())
    await second_ready.wait()
    release_first.set()
    await first_task
    assert state.lifespan_active is True
    assert events == ["enter"]

    release_second.set()
    await second_task
    assert state.lifespan_active is False
    assert state.status == "assembled"
    assert events == ["enter", "exit"]


@pytest.mark.asyncio
async def test_cancelled_startup_waiter_does_not_cancel_shared_lifespan() -> None:
    state = SimpleNamespace(lifespan_active=False, status="assembled")
    startup = threading.Event()
    events: list[str] = []

    @asynccontextmanager
    async def lifespan(_app):
        await asyncio.to_thread(startup.wait)
        state.lifespan_active = True
        state.status = "ready"
        events.append("enter")
        try:
            yield
        finally:
            events.append("exit")
            state.lifespan_active = False
            state.status = "assembled"

    instance = SimpleNamespace(name="coordinator-cancel", runtime_state=state)
    primary = SimpleNamespace(router=SimpleNamespace(lifespan_context=lifespan))
    coordinator = ApplicationLifespanCoordinator(instance, primary)

    cancelled = asyncio.create_task(coordinator._acquire())
    await asyncio.sleep(0)
    waiting = asyncio.create_task(coordinator._acquire())
    await asyncio.sleep(0)
    cancelled.cancel()
    with pytest.raises(asyncio.CancelledError):
        await cancelled

    startup.set()
    assert await waiting is True
    assert state.status == "ready"
    await coordinator._release(True)
    assert state.status == "assembled"
    assert events == ["enter", "exit"]


@pytest.mark.asyncio
async def test_an_acquire_that_is_cancelled_before_it_starts_leaves_no_coroutine() -> None:
    @asynccontextmanager
    async def lifespan(_app):
        yield

    instance = SimpleNamespace(name="coordinator-early-cancel", runtime_state=SimpleNamespace())
    primary = SimpleNamespace(router=SimpleNamespace(lifespan_context=lifespan))
    coordinator = ApplicationLifespanCoordinator(instance, primary)

    busy = threading.Event()
    owner_loop = coordinator._ensure_owner_loop()
    owner_loop.call_soon_threadsafe(busy.wait)

    early = asyncio.create_task(coordinator._acquire())
    await asyncio.sleep(0)
    early.cancel()
    with pytest.raises(asyncio.CancelledError):
        await early
    busy.set()
    coordinator._release_submission(owner_loop)
    owner_thread = coordinator._owner_thread
    if owner_thread is not None:
        await asyncio.to_thread(owner_thread.join, 5)
    assert coordinator._leases == 0
    gc.collect()  # a coroutine that never ran gives a warning here, and it fails the test


def _recorded_coordinator(
    events: list[str],
    *,
    starting: threading.Event | None = None,
    may_start: threading.Event | None = None,
    shutdown_timeout_seconds: float = 5.0,
) -> ApplicationLifespanCoordinator:
    @asynccontextmanager
    async def lifespan(_app):
        events.append("enter")
        if starting is not None:
            starting.set()
        while may_start is not None and not may_start.is_set():
            await asyncio.sleep(0.005)
        try:
            yield
        finally:
            await asyncio.sleep(0.05)
            events.append("exit")

    instance = SimpleNamespace(
        name="coordinator-cancelled-start",
        runtime_state=SimpleNamespace(),
        shutdown_timeout_seconds=shutdown_timeout_seconds,
    )
    primary = SimpleNamespace(router=SimpleNamespace(lifespan_context=lifespan))
    return ApplicationLifespanCoordinator(instance, primary)


async def _hold(coordinator: ApplicationLifespanCoordinator, entered: asyncio.Event) -> None:
    async with coordinator.lease():
        entered.set()
        await asyncio.Event().wait()


@pytest.mark.asyncio
async def test_a_cancelled_start_ends_only_after_its_shutdown() -> None:
    # The process can end directly after the cancellation, so the shutdown must be complete then.
    for turns in range(40):
        events: list[str] = []
        starting = threading.Event()
        coordinator = _recorded_coordinator(events, starting=starting)
        task = asyncio.create_task(_hold(coordinator, asyncio.Event()))
        while not starting.is_set():
            await asyncio.sleep(0)
        for _ in range(turns):
            await asyncio.sleep(0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert events == ["enter", "exit"], turns


@pytest.mark.asyncio
async def test_a_cancelled_start_does_not_wait_for_a_lifespan_that_another_lease_uses() -> None:
    events: list[str] = []
    starting, may_start = threading.Event(), threading.Event()
    coordinator = _recorded_coordinator(events, starting=starting, may_start=may_start)
    entered = asyncio.Event()
    kept = asyncio.create_task(_hold(coordinator, entered))
    await asyncio.to_thread(starting.wait, 5)
    cancelled = asyncio.create_task(_hold(coordinator, asyncio.Event()))
    await asyncio.sleep(0.05)

    cancelled.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(cancelled, timeout=2)
    assert events == ["enter"]

    may_start.set()
    await asyncio.wait_for(entered.wait(), timeout=5)
    kept.cancel()
    with pytest.raises(asyncio.CancelledError):
        await kept
    assert events == ["enter", "exit"]


@pytest.mark.asyncio
async def test_a_cancelled_start_that_cannot_end_stops_waiting_with_a_warning(
    caplog: pytest.LogCaptureFixture,
) -> None:
    events: list[str] = []
    starting, may_start = threading.Event(), threading.Event()
    coordinator = _recorded_coordinator(
        events, starting=starting, may_start=may_start, shutdown_timeout_seconds=0.2
    )
    task = asyncio.create_task(_hold(coordinator, asyncio.Event()))
    await asyncio.to_thread(starting.wait, 5)
    task.cancel()
    try:
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, timeout=2)
        assert events == ["enter"]
        assert "did not end within 0.2 s" in caplog.text
    finally:
        owner_thread = coordinator._owner_thread
        may_start.set()
        if owner_thread is not None:
            await asyncio.to_thread(owner_thread.join, 5)


@pytest.mark.asyncio
async def test_cancelled_acquire_after_owner_completion_releases_unobserved_lease(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state = SimpleNamespace(lifespan_active=False, status="assembled")
    events: list[str] = []

    @asynccontextmanager
    async def lifespan(_app):
        state.lifespan_active = True
        state.status = "ready"
        events.append("enter")
        try:
            yield
        finally:
            events.append("exit")
            state.lifespan_active = False
            state.status = "assembled"

    instance = SimpleNamespace(name="coordinator-reservation-cancel", runtime_state=state)
    primary = SimpleNamespace(router=SimpleNamespace(lifespan_context=lifespan))
    coordinator = ApplicationLifespanCoordinator(instance, primary)
    transfer_started = threading.Event()
    allow_transfer = threading.Event()
    caller_loop = asyncio.get_running_loop()
    call_soon_threadsafe = caller_loop.call_soon_threadsafe

    def hold_acquire_transfer(callback, *args, **kwargs):
        if getattr(callback, "__name__", None) == "transfer":
            transfer_started.set()
            allow_transfer.wait(3)
        return call_soon_threadsafe(callback, *args, **kwargs)

    monkeypatch.setattr(caller_loop, "call_soon_threadsafe", hold_acquire_transfer)

    cancelled = asyncio.create_task(coordinator._acquire())
    assert await asyncio.to_thread(transfer_started.wait, 3)
    assert coordinator._leases == 1
    cancelled.cancel()
    with pytest.raises(asyncio.CancelledError):
        await cancelled
    allow_transfer.set()

    try:
        await asyncio.wait_for(_wait_for_status(state, "assembled"), timeout=10)
    finally:
        if coordinator._owner_task is not None:
            await coordinator._release(True)

    assert events == ["enter", "exit"]
    assert coordinator._leases == 0


def test_cancelled_acquire_after_source_completion_releases_unobserved_lease(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state = SimpleNamespace(lifespan_active=False, status="assembled")
    events: list[str] = []

    @asynccontextmanager
    async def lifespan(_app):
        state.lifespan_active = True
        state.status = "ready"
        events.append("enter")
        try:
            yield
        finally:
            events.append("exit")
            state.lifespan_active = False
            state.status = "assembled"

    instance = SimpleNamespace(name="coordinator-source-cancel", runtime_state=state)
    primary = SimpleNamespace(router=SimpleNamespace(lifespan_context=lifespan))
    coordinator = ApplicationLifespanCoordinator(instance, primary)
    source_done = threading.Event()
    allow_chain = threading.Event()
    caller_ready = threading.Event()
    caller_cancelled = threading.Event()
    caller_finished = threading.Event()
    caller_loop: list[asyncio.AbstractEventLoop] = []
    caller_task: list[asyncio.Task[bool]] = []
    chain_future = asyncio_futures._chain_future

    def hold_source_completion(source, destination):
        def hold(_source):
            source_done.set()
            allow_chain.wait(3)

        source.add_done_callback(hold)
        chain_future(source, destination)

    monkeypatch.setattr(asyncio_futures, "_chain_future", hold_source_completion)

    try:

        async def run() -> None:
            caller_loop.append(asyncio.get_running_loop())
            task = asyncio.create_task(coordinator._acquire())
            caller_task.append(task)
            caller_ready.set()
            try:
                await task
            except asyncio.CancelledError:
                caller_cancelled.set()
            finally:
                caller_finished.set()

        caller = threading.Thread(target=lambda: asyncio.run(run()))
        caller.start()
        assert caller_ready.wait(3)
        assert source_done.wait(3)
        assert coordinator._leases == 1
        assert state.status == "ready"
        caller_loop[0].call_soon_threadsafe(caller_task[0].cancel)
        assert caller_cancelled.wait(3)
        allow_chain.set()
        assert caller_finished.wait(3)

        for _ in range(100):
            if state.status == "assembled":
                break
            time.sleep(0.01)
        assert state.status == "assembled"
    finally:
        allow_chain.set()
        if coordinator._owner_task is not None:
            asyncio.run(coordinator._release(True))
        if "caller" in locals():
            caller.join(3)

    assert events == ["enter", "exit"]
    assert coordinator._leases == 0


@pytest.mark.asyncio
async def test_cancelled_release_waits_for_owner_cleanup() -> None:
    state = SimpleNamespace(lifespan_active=False, status="assembled")
    cleanup = threading.Event()
    cleanup_started = threading.Event()

    @asynccontextmanager
    async def lifespan(_app):
        state.lifespan_active = True
        state.status = "ready"
        try:
            yield
        finally:
            cleanup_started.set()
            await asyncio.to_thread(cleanup.wait)
            state.lifespan_active = False
            state.status = "assembled"

    instance = SimpleNamespace(name="coordinator-release-cancel", runtime_state=state)
    primary = SimpleNamespace(router=SimpleNamespace(lifespan_context=lifespan))
    coordinator = ApplicationLifespanCoordinator(instance, primary)
    assert await coordinator._acquire() is True

    release = asyncio.create_task(coordinator._release(True))
    await asyncio.to_thread(cleanup_started.wait)
    release.cancel()
    with pytest.raises(asyncio.CancelledError):
        await release

    assert state.status == "ready"
    cleanup.set()
    # The cleanup finishes on the owner thread; wait for it, not for event-loop turns.
    deadline = time.monotonic() + 5
    while state.status != "assembled" and time.monotonic() < deadline:
        await asyncio.sleep(0.01)
    assert state.status == "assembled"


@pytest.mark.asyncio
async def test_final_lease_stops_owner_loop() -> None:
    state = SimpleNamespace(lifespan_active=False, status="assembled")

    @asynccontextmanager
    async def lifespan(_app):
        state.lifespan_active = True
        try:
            yield
        finally:
            state.lifespan_active = False

    instance = SimpleNamespace(name="coordinator-stop", runtime_state=state)
    primary = SimpleNamespace(router=SimpleNamespace(lifespan_context=lifespan))
    coordinator = ApplicationLifespanCoordinator(instance, primary)
    assert await coordinator._acquire() is True
    owner_thread = coordinator._owner_thread
    assert owner_thread is not None
    await coordinator._release(True)

    # The owner loop stops on its own thread after the final release.
    await asyncio.to_thread(owner_thread.join, 5)
    assert not owner_thread.is_alive()
    assert coordinator._owner_loop is None


async def _wait_for_status(state: SimpleNamespace, expected: str) -> None:
    while state.status != expected:
        await asyncio.sleep(0)


def test_concurrent_first_acquire_uses_one_owner_thread() -> None:
    state = SimpleNamespace(lifespan_active=False, status="assembled")
    entered = threading.Event()
    both_acquired = threading.Event()
    release = threading.Event()
    owner_threads: list[threading.Thread | None] = []
    failures: list[BaseException] = []
    acquired_lock = threading.Lock()

    @asynccontextmanager
    async def lifespan(_app):
        state.lifespan_active = True
        entered.set()
        try:
            yield
        finally:
            state.lifespan_active = False

    coordinator = ApplicationLifespanCoordinator(
        SimpleNamespace(name="coordinator-concurrent", runtime_state=state),
        SimpleNamespace(router=SimpleNamespace(lifespan_context=lifespan)),
    )

    def hold() -> None:
        async def run() -> None:
            try:
                assert await coordinator._acquire() is True
                with acquired_lock:
                    owner_threads.append(coordinator._owner_thread)
                    if len(owner_threads) == 2:
                        both_acquired.set()
                await asyncio.to_thread(release.wait)
                await coordinator._release(True)
            except BaseException as exc:
                with acquired_lock:
                    failures.append(exc)
                raise

        asyncio.run(run())

    first = threading.Thread(target=hold)
    second = threading.Thread(target=hold)
    first.start()
    second.start()
    assert entered.wait(3)
    assert both_acquired.wait(3)
    release.set()
    first.join(3)
    second.join(3)

    assert not first.is_alive()
    assert not second.is_alive()
    assert not failures
    owners = {thread for thread in owner_threads if thread is not None}
    assert len({thread.ident for thread in owners}) == 1
    # The owner loop stops on its own thread after the final release.
    for owner in owners:
        owner.join(5)
    assert coordinator._owner_loop is None


def test_owner_loop_stops_when_the_last_submission_ends_on_another_thread() -> None:
    # A submission whose owner work finishes before its done callback is added runs that
    # callback on the caller's thread; the idle owner loop must still be told to stop.
    state = SimpleNamespace(lifespan_active=False, status="assembled")
    coordinator = ApplicationLifespanCoordinator(
        SimpleNamespace(name="coordinator-foreign-release", runtime_state=state),
        SimpleNamespace(router=SimpleNamespace(lifespan_context=None)),
    )
    loop = coordinator._ensure_owner_loop()
    owner = coordinator._owner_thread
    assert owner is not None

    coordinator._release_submission(loop)

    owner.join(5)
    assert not owner.is_alive()
    assert coordinator._owner_loop is None
