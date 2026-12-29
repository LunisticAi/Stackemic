from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from stackemic.runtime.application_service.cli_scheduler import (
    CliQueueTimeout,
    CliSchedulerOverloaded,
    WorkspaceCliScheduler,
)


def _value(value: object):
    async def invocation() -> object:
        return value

    return invocation


def _blocked(started: asyncio.Event, release: asyncio.Event, value: object = None):
    async def invocation() -> object:
        started.set()
        await release.wait()
        return value

    return invocation


async def _wait_for(predicate, *, timeout: float = 20.0) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        if predicate():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("condition was not reached")


@pytest.mark.asyncio
async def test_canceling_queued_invocation_prevents_callable_from_running(
    tmp_path: Path,
) -> None:
    scheduler = WorkspaceCliScheduler()
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    first_started = asyncio.Event()
    release_first = asyncio.Event()
    abandoned_started = asyncio.Event()

    async def abandoned_invocation() -> None:
        abandoned_started.set()

    first_handle = await scheduler.submit(
        workspace, _blocked(first_started, release_first, "first")
    )
    await asyncio.wait_for(first_started.wait(), 2)
    for _index in range(20):
        abandoned = await scheduler.submit(workspace, abandoned_invocation)
        await abandoned.disconnect()
    release_first.set()

    assert await first_handle.result() == "first"
    live = await scheduler.submit(workspace, _value("live"))
    assert await live.result() == "live"
    assert not abandoned_started.is_set()
    assert scheduler.snapshot()["canceled_before_start_total"] == 20


@pytest.mark.asyncio
async def test_running_disconnect_cancels_execution_and_holds_workspace_until_it_stops(
    tmp_path: Path,
) -> None:
    scheduler = WorkspaceCliScheduler()
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    first_started = asyncio.Event()
    stop_requested = asyncio.Event()
    finish_stop = asyncio.Event()
    second_started = asyncio.Event()

    async def first() -> None:
        first_started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            stop_requested.set()
            await finish_stop.wait()
            raise

    async def second() -> str:
        second_started.set()
        return "second"

    first_handle = await scheduler.submit(workspace, first)
    await asyncio.wait_for(first_started.wait(), 2)
    await first_handle.disconnect()
    await asyncio.wait_for(stop_requested.wait(), 2)
    second_handle = await scheduler.submit(workspace, second)

    await asyncio.sleep(0.05)
    assert not second_started.is_set()
    canceling = scheduler.snapshot()
    assert canceling["canceling"] == 1
    assert canceling["running"] == 1
    assert scheduler.diagnostic(first_handle.invocation_id)["state"] == "canceling"

    finish_stop.set()
    assert await second_handle.result() == "second"
    snapshot = scheduler.snapshot()
    assert snapshot["canceling"] == 0
    assert snapshot["canceled_while_running_total"] == 1
    diagnostic = scheduler.diagnostic(first_handle.invocation_id)
    assert diagnostic is not None
    assert diagnostic["state"] == "canceled"
    assert diagnostic["cancellation_outcome"] == "client_disconnected"


@pytest.mark.asyncio
async def test_running_invocation_is_not_canceled_while_another_client_waits(
    tmp_path: Path,
) -> None:
    scheduler = WorkspaceCliScheduler()
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    started = asyncio.Event()
    release = asyncio.Event()

    first = await scheduler.submit(
        workspace,
        _blocked(started, release, "shared"),
        read_only=True,
        coalescing_key="same-input",
    )
    second = await scheduler.submit(
        workspace,
        _value("unused"),
        read_only=True,
        coalescing_key="same-input",
    )
    await asyncio.wait_for(started.wait(), 2)
    await first.disconnect()
    release.set()

    assert await second.result() == "shared"
    assert scheduler.snapshot()["canceled_while_running_total"] == 0


@pytest.mark.asyncio
async def test_queued_invocation_expires_at_its_queue_timeout(tmp_path: Path) -> None:
    scheduler = WorkspaceCliScheduler()
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    started = asyncio.Event()
    release = asyncio.Event()
    expired_started = asyncio.Event()

    async def expired_invocation() -> None:
        expired_started.set()

    running = await scheduler.submit(workspace, _blocked(started, release, "first"))
    await asyncio.wait_for(started.wait(), 2)
    expiring = await scheduler.submit(
        workspace,
        expired_invocation,
        queue_timeout_seconds=0.05,
    )

    with pytest.raises(CliQueueTimeout) as raised:
        await expiring.result()

    assert raised.value.queue_timeout_seconds == 0.05
    assert raised.value.diagnostic["state"] == "expired"
    assert raised.value.diagnostic["queue_position"] == 1
    assert raised.value.diagnostic["queue_wait_seconds"] >= 0.05
    assert raised.value.diagnostic["cancellation_outcome"] == "queue_timeout"
    assert "0.05" in str(raised.value)
    assert scheduler.snapshot()["queue_timeout_total"] == 1
    assert scheduler.snapshot()["queued"] == 0
    stored = scheduler.diagnostic(expiring.invocation_id)
    assert stored is not None
    assert stored["state"] == "expired"

    release.set()
    assert await running.result() == "first"
    after = await scheduler.submit(workspace, _value("after"), queue_timeout_seconds=0.05)
    assert await after.result() == "after"
    assert not expired_started.is_set()


@pytest.mark.asyncio
async def test_queue_timeout_does_not_limit_started_execution(tmp_path: Path) -> None:
    scheduler = WorkspaceCliScheduler()
    workspace = tmp_path / "workspace"
    workspace.mkdir()

    async def slow() -> str:
        await asyncio.sleep(0.15)
        return "finished"

    handle = await scheduler.submit(workspace, slow, queue_timeout_seconds=0.05)

    assert await handle.result() == "finished"
    assert scheduler.snapshot()["queue_timeout_total"] == 0


@pytest.mark.asyncio
async def test_coalesced_client_extends_the_shared_queue_timeout(tmp_path: Path) -> None:
    scheduler = WorkspaceCliScheduler()
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    started = asyncio.Event()
    release = asyncio.Event()

    running = await scheduler.submit(workspace, _blocked(started, release))
    await asyncio.wait_for(started.wait(), 2)
    first = await scheduler.submit(
        workspace,
        _value("read"),
        read_only=True,
        coalescing_key="same-input",
        queue_timeout_seconds=0.05,
    )
    second = await scheduler.submit(
        workspace,
        _value("unused"),
        read_only=True,
        coalescing_key="same-input",
        queue_timeout_seconds=5,
    )
    await asyncio.sleep(0.15)
    release.set()

    assert first.invocation_id == second.invocation_id
    assert await asyncio.gather(first.result(), second.result()) == ["read", "read"]
    await running.result()


@pytest.mark.asyncio
async def test_per_workspace_queue_limit_rejects_excess_work(tmp_path: Path) -> None:
    scheduler = WorkspaceCliScheduler(max_queued_per_workspace=1)
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    started = asyncio.Event()
    release = asyncio.Event()

    running = await scheduler.submit(workspace, _blocked(started, release))
    await asyncio.wait_for(started.wait(), 2)
    queued = await scheduler.submit(workspace, _value(None))

    with pytest.raises(CliSchedulerOverloaded) as raised:
        await scheduler.submit(workspace, _value(None))

    assert raised.value.reason == "workspace_queue_full"
    assert raised.value.queue_depth == 1
    release.set()
    await running.result()
    await queued.result()


@pytest.mark.asyncio
async def test_global_active_limit_is_race_safe(tmp_path: Path) -> None:
    scheduler = WorkspaceCliScheduler(max_active=3, max_running=1)
    release = asyncio.Event()

    async def admit(index: int):
        workspace = tmp_path / str(index)
        workspace.mkdir()
        try:
            return await scheduler.submit(workspace, _blocked(asyncio.Event(), release))
        except CliSchedulerOverloaded as exc:
            return exc

    admitted = await asyncio.gather(*(admit(index) for index in range(10)))
    handles = [item for item in admitted if not isinstance(item, CliSchedulerOverloaded)]
    rejected = [item for item in admitted if isinstance(item, CliSchedulerOverloaded)]

    assert len(handles) == 3
    assert len(rejected) == 7
    assert {item.reason for item in rejected} == {"global_active_full"}
    assert scheduler.snapshot()["active"] == 3
    release.set()
    await asyncio.gather(*(handle.result() for handle in handles))


@pytest.mark.asyncio
async def test_global_running_limit_bounds_concurrent_execution(tmp_path: Path) -> None:
    scheduler = WorkspaceCliScheduler(max_active=8, max_running=2)
    release = asyncio.Event()
    active = 0
    highest = 0

    async def blocked() -> None:
        nonlocal active, highest
        active += 1
        highest = max(highest, active)
        try:
            await release.wait()
        finally:
            active -= 1

    handles = []
    for index in range(5):
        workspace = tmp_path / str(index)
        workspace.mkdir()
        handles.append(await scheduler.submit(workspace, blocked))

    await _wait_for(lambda: scheduler.snapshot()["running"] == 2)
    await asyncio.sleep(0.05)
    assert highest == 2
    assert scheduler.snapshot()["queued"] == 3
    release.set()
    await asyncio.gather(*(handle.result() for handle in handles))


@pytest.mark.asyncio
async def test_snapshot_and_invocation_diagnostics_are_bounded_and_private(
    tmp_path: Path,
) -> None:
    scheduler = WorkspaceCliScheduler(
        max_queued_per_workspace=2,
        max_active=4,
        max_running=1,
    )
    workspace = tmp_path / "secret-workspace"
    workspace.mkdir()
    started = asyncio.Event()
    finish_stop = asyncio.Event()
    secret = "credential=do-not-expose"

    async def blocked() -> None:
        assert secret
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            await finish_stop.wait()

    handle = await scheduler.submit(workspace, blocked, command_category="status")
    await asyncio.wait_for(started.wait(), 2)
    await handle.disconnect()
    await asyncio.sleep(0.02)

    snapshot = scheduler.snapshot()
    diagnostic = scheduler.diagnostic(handle.invocation_id)
    encoded = json.dumps({"snapshot": snapshot, "diagnostic": diagnostic})

    assert snapshot["capacity"] == {
        "global_active": 4,
        "global_running": 1,
        "workspace_queued": 2,
    }
    assert snapshot["oldest_canceling_age_seconds"] > 0
    assert diagnostic is not None
    assert diagnostic["state"] == "canceling"
    assert diagnostic["category"] == "status"
    assert "secret-workspace" not in encoded
    assert "do-not-expose" not in encoded

    finish_stop.set()
    await _wait_for(lambda: scheduler.snapshot()["active"] == 0)


@pytest.mark.asyncio
async def test_equivalent_read_only_invocations_coalesce(tmp_path: Path) -> None:
    scheduler = WorkspaceCliScheduler()
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    release = asyncio.Event()
    calls = 0

    async def read() -> str:
        nonlocal calls
        calls += 1
        await release.wait()
        return "shared"

    first = await scheduler.submit(
        workspace,
        read,
        read_only=True,
        coalescing_key="same-input",
    )
    second = await scheduler.submit(
        workspace,
        read,
        read_only=True,
        coalescing_key="same-input",
    )

    assert first.invocation_id == second.invocation_id
    release.set()
    assert await asyncio.gather(first.result(), second.result()) == ["shared", "shared"]
    assert calls == 1


@pytest.mark.asyncio
async def test_read_only_invocation_does_not_coalesce_across_mutation(
    tmp_path: Path,
) -> None:
    scheduler = WorkspaceCliScheduler()
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    first_started = asyncio.Event()
    release_first = asyncio.Event()
    order: list[str] = []

    async def first_read() -> str:
        order.append("first-read")
        first_started.set()
        await release_first.wait()
        return "before"

    async def mutation_invocation() -> None:
        order.append("mutation")

    async def second_read() -> str:
        order.append("second-read")
        return "after"

    first = await scheduler.submit(
        workspace,
        first_read,
        read_only=True,
        coalescing_key="same-input",
    )
    await asyncio.wait_for(first_started.wait(), 2)
    mutation = await scheduler.submit(workspace, mutation_invocation)
    second = await scheduler.submit(
        workspace,
        second_read,
        read_only=True,
        coalescing_key="same-input",
    )

    assert second.invocation_id != first.invocation_id
    release_first.set()
    assert await asyncio.gather(first.result(), mutation.result(), second.result()) == [
        "before",
        None,
        "after",
    ]
    assert order == ["first-read", "mutation", "second-read"]


@pytest.mark.asyncio
async def test_canceling_read_does_not_accept_coalesced_clients(tmp_path: Path) -> None:
    scheduler = WorkspaceCliScheduler()
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    first_started = asyncio.Event()
    finish_stop = asyncio.Event()

    async def first_read() -> str:
        first_started.set()
        try:
            await asyncio.Event().wait()
        finally:
            await finish_stop.wait()
        return "unreachable"

    first = await scheduler.submit(
        workspace,
        first_read,
        read_only=True,
        coalescing_key="same-input",
    )
    await asyncio.wait_for(first_started.wait(), 2)
    await first.disconnect()
    second = await scheduler.submit(
        workspace,
        _value("after"),
        read_only=True,
        coalescing_key="same-input",
    )

    assert second.invocation_id != first.invocation_id
    finish_stop.set()
    assert await second.result() == "after"


@pytest.mark.asyncio
async def test_coalesced_clients_share_global_admission_capacity(tmp_path: Path) -> None:
    scheduler = WorkspaceCliScheduler(max_active=2, max_running=1)
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    release = asyncio.Event()

    first = await scheduler.submit(
        workspace,
        _blocked(asyncio.Event(), release),
        read_only=True,
        coalescing_key="same-input",
    )
    second = await scheduler.submit(
        workspace,
        _value(None),
        read_only=True,
        coalescing_key="same-input",
    )

    with pytest.raises(CliSchedulerOverloaded) as raised:
        await scheduler.submit(tmp_path, _value(None))

    assert raised.value.reason == "global_active_full"
    assert scheduler.snapshot()["clients"] == 2
    release.set()
    await asyncio.gather(first.result(), second.result())


@pytest.mark.asyncio
async def test_mutation_invocations_never_coalesce(tmp_path: Path) -> None:
    scheduler = WorkspaceCliScheduler()
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    calls = 0

    async def mutate() -> int:
        nonlocal calls
        calls += 1
        return calls

    first = await scheduler.submit(
        workspace,
        mutate,
        read_only=False,
        coalescing_key="same-input",
    )
    second = await scheduler.submit(
        workspace,
        mutate,
        read_only=False,
        coalescing_key="same-input",
    )

    assert first.invocation_id != second.invocation_id
    assert await asyncio.gather(first.result(), second.result()) == [1, 2]
    assert calls == 2


def test_environment_limits_are_validated_and_running_defaults_to_processor_capacity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("STACKEMIC_RUNTIME_CLI_MAX_QUEUED_PER_WORKSPACE", "3")
    monkeypatch.setenv("STACKEMIC_RUNTIME_CLI_MAX_ACTIVE", "16")
    monkeypatch.delenv("STACKEMIC_RUNTIME_CLI_MAX_RUNNING", raising=False)
    monkeypatch.setattr("os.cpu_count", lambda: 6)

    assert WorkspaceCliScheduler.from_environment().snapshot()["capacity"] == {
        "global_active": 16,
        "global_running": 6,
        "workspace_queued": 3,
    }

    monkeypatch.setattr("os.cpu_count", lambda: 64)
    assert WorkspaceCliScheduler.from_environment().max_running == 8

    monkeypatch.setenv("STACKEMIC_RUNTIME_CLI_MAX_ACTIVE", "4")
    assert WorkspaceCliScheduler.from_environment().max_running == 4

    monkeypatch.setattr("os.cpu_count", lambda: None)
    assert WorkspaceCliScheduler.from_environment().max_running == 1

    monkeypatch.setenv("STACKEMIC_RUNTIME_CLI_MAX_ACTIVE", "0")
    with pytest.raises(ValueError, match="positive integer"):
        WorkspaceCliScheduler.from_environment()


@pytest.mark.asyncio
async def test_terminal_invocation_diagnostics_have_a_fixed_retention_bound(
    tmp_path: Path,
) -> None:
    scheduler = WorkspaceCliScheduler()
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    invocation_ids = []

    for index in range(70):
        handle = await scheduler.submit(workspace, _value(index))
        invocation_ids.append(handle.invocation_id)
        await handle.result()

    assert scheduler.diagnostic(invocation_ids[0]) is None
    assert scheduler.diagnostic(invocation_ids[-1])["state"] == "completed"
    assert scheduler.diagnostic(invocation_ids[-1])["clients"] == 0

    scheduler.shutdown()
    with pytest.raises(RuntimeError, match="closed"):
        await scheduler.submit(workspace, _value(None))


@pytest.mark.asyncio
async def test_queue_wait_diagnostic_remains_stable_after_completion(tmp_path: Path) -> None:
    scheduler = WorkspaceCliScheduler(max_running=1)
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    started = asyncio.Event()
    release = asyncio.Event()

    first = await scheduler.submit(workspace, _blocked(started, release))
    await asyncio.wait_for(started.wait(), 2)
    second = await scheduler.submit(workspace, _value("done"))
    await asyncio.sleep(0.02)

    queued = scheduler.diagnostic(second.invocation_id)
    assert queued is not None
    assert queued["queue_position"] == 1
    assert queued["queue_wait_seconds"] > 0
    assert second.queued

    release.set()
    await first.result()
    assert await second.result() == "done"
    assert not second.queued
    completed = scheduler.diagnostic(second.invocation_id)
    assert completed is not None
    assert completed["state"] == "completed"
    assert completed["queue_position"] is None
    assert completed["queue_wait_seconds"] >= queued["queue_wait_seconds"]
