"""The capacity ledger and the machine reader, with an injected clock and samples."""

from __future__ import annotations

import math
import os
import threading
import time
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from stackemic.mesh.resources import JobDemand, NodeCapacity, ResourceSample
from stackemic.runtime.network.capacity import CapacityLedger, CapacityMonitor, read_machine

GIB = 1024**3


class Clock:
    now = 100.0

    def __call__(self) -> float:
        return self.now


def ledger(clock: Clock | None = None, **capacity: Any) -> CapacityLedger:
    options: dict[str, Any] = {
        "max_cpus": 8.0,
        "max_memory_bytes": 100 * GIB,
        "gpu_slots": 2,
        "sample": ResourceSample,  # a source of its own measures the same CPUs that jobs may use
        **capacity,
    }
    return CapacityLedger(NodeCapacity(**options), slots_free=lambda: 3, clock=clock or Clock())


def test_free_capacity_is_the_smaller_of_both_views_never_their_sum() -> None:
    node = ledger()
    node.reserve(("a",), JobDemand(cpus=3, memory_bytes=30 * GIB, gpu=1))
    node.record(ResourceSample(cpus_used=2.0, memory_free_bytes=90 * GIB))

    free = node.current()

    assert (free.cpus_free, free.memory_free_bytes, free.gpu_slots_free) == (5.0, 70 * GIB, 1)
    assert free.slots_free == 3
    node.record(ResourceSample(cpus_used=7.0, memory_free_bytes=10 * GIB))
    assert (node.current().cpus_free, node.current().memory_free_bytes) == (1.0, 10 * GIB)
    node.record(ResourceSample(cpus_used=20.0))
    assert node.current().cpus_free == 0.0


def test_the_load_of_other_programs_uses_the_cpus_outside_the_limit_first(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(os, "cpu_count", lambda: 32)
    node = ledger(Clock(), max_cpus=4.0, sample=None, calm_seconds=0.0)

    node.record(ResourceSample(cpus_used=6.0))
    assert (node.current().cpus_total, node.current().cpus_free) == (4.0, 4.0)
    assert node.current().calm is True  # 6 of 32 CPUs
    assert node.try_reserve(("job",), JobDemand(cpus=3))
    assert node.current().cpus_free == 1.0

    node.record(ResourceSample(cpus_used=30.0))
    assert node.free(("job",)) and node.current().cpus_free == 2.0
    assert node.current().calm is False


@pytest.mark.parametrize(
    "demand",
    [JobDemand(cpus=8), JobDemand(memory_bytes=100 * GIB + 1), JobDemand(gpu=3)],
)
def test_a_reservation_is_all_or_nothing(demand: JobDemand) -> None:
    node = ledger()
    node.reserve(("held",), JobDemand(cpus=1))
    before = node.current()

    assert node.try_reserve(("new",), demand) is False
    assert node.current() == before


def test_an_idle_node_accepts_any_cpu_demand_but_no_extra_memory_or_gpu() -> None:
    node = ledger()
    assert node.try_reserve(("unknown",), JobDemand(cpus=64))
    assert node.free(("unknown",))
    node.record(ResourceSample(cpus_used=4.0))
    assert node.try_reserve(("half",), JobDemand(cpus=64))
    assert node.free(("half",))
    node.record(ResourceSample(cpus_used=4.1))
    assert not node.try_reserve(("busy",), JobDemand(cpus=64))
    assert not node.try_reserve(("memory",), JobDemand(memory_bytes=101 * GIB))
    assert not node.try_reserve(("gpu",), JobDemand(gpu=3))


def test_a_node_with_any_reservation_has_no_cpu_exception() -> None:
    node = ledger()
    node.reserve(("held",), JobDemand())

    assert not node.try_reserve(("new",), JobDemand(cpus=64))


def test_reserve_counts_at_once_and_replaces_the_same_key_and_free_runs_twice() -> None:
    node = ledger()
    node.reserve(("a",), JobDemand(cpus=20))
    assert node.current().cpus_free == 0.0
    node.reserve(("a",), JobDemand(cpus=2))
    assert node.current().cpus_free == 6.0
    assert node.free(("a",)) is True
    assert node.free(("a",)) is False
    assert node.current().cpus_free == 8.0


def test_withdraw_frees_only_work_that_did_not_start() -> None:
    node = ledger()
    assert node.try_reserve(("admitted",), JobDemand(cpus=2))
    assert node.try_reserve(("started",), JobDemand(cpus=3))
    node.reserve(("started",), JobDemand(cpus=3))

    node.withdraw(("admitted",))
    node.withdraw(("started",))
    node.withdraw(("unknown",))

    assert node.current().cpus_free == 5.0


def test_reservations_of_many_threads_never_pass_the_limit(monkeypatch: Any) -> None:
    node = ledger()
    node.reserve(("first",), JobDemand(cpus=1))
    free_cpus = node._free_cpus

    def slow_free_cpus(reserved: JobDemand) -> float:
        free = free_cpus(reserved)
        time.sleep(0.001)  # lets another thread in between the check and the reservation
        return free

    monkeypatch.setattr(node, "_free_cpus", slow_free_cpus)
    accepted: list[int] = []
    start = threading.Barrier(50)

    def take(index: int) -> None:
        start.wait()
        if node.try_reserve(("t", str(index)), JobDemand(cpus=1)):
            accepted.append(index)

    threads = [threading.Thread(target=take, args=(index,)) for index in range(50)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert len(accepted) == 7


def test_a_steady_load_with_noise_publishes_the_same_values() -> None:
    node = ledger()
    base = ResourceSample(
        cpus_used=2.0,
        memory_free_bytes=50 * GIB,
        disk_free_bytes=200 * GIB,
        cpu_waiting=10.0,
        memory_waiting=2.0,
    )
    node.record(base)
    first = node.published()

    for sign in (1, -1, 1):
        node.record(
            replace(
                base,
                cpus_used=2.0 + 0.1 * sign,
                memory_free_bytes=(50 + sign) * GIB,
                disk_free_bytes=200 * GIB + sign * GIB // 2,
                cpu_waiting=10.0 + 4 * sign,
                memory_waiting=2.0 + sign,
            )
        )
        assert node.published() == first

    node.record(replace(base, cpus_used=2.5))
    assert node.published().cpus_free == 5.5


def test_a_node_is_calm_after_a_low_load_for_the_whole_time() -> None:
    clock = Clock()
    node = ledger(clock, calm_seconds=60.0, calm_load=0.25)
    assert node.current().calm is None
    node.record(ResourceSample(cpus_used=2.0))
    assert node.current().calm is False
    clock.now += 60
    assert node.current().calm is True

    node.reserve(("job", "1"), JobDemand(), local=True)
    assert node.current().calm is False
    node.free(("job", "1"))
    for sample in (
        ResourceSample(cpus_used=2.0, on_battery=True),
        ResourceSample(cpus_used=2.0, metered=True),
    ):
        node.record(sample)
        assert node.current().calm is False
    node.record(ResourceSample(cpus_used=2.1))
    node.record(ResourceSample(cpus_used=2.0))
    assert node.current().calm is False


def monitor_of(node: CapacityLedger, notices: list[str], path: Path) -> CapacityMonitor:
    runtime = SimpleNamespace(
        config=SimpleNamespace(heartbeat_interval_seconds=0.01, advertise={}),
        key_dir=path,
        peers=SimpleNamespace(resources_changed=lambda: notices.append("record")),
        admission_changed=lambda: notices.append("admission"),
    )
    return CapacityMonitor(runtime, node)


async def test_the_monitor_announces_only_changed_values(tmp_path: Path) -> None:
    samples = [ResourceSample(cpus_used=2.0)] * 2 + [ResourceSample(cpus_used=6.0)]
    node = ledger(sample=lambda: samples.pop(0))
    notices: list[str] = []
    monitor = monitor_of(node, notices, tmp_path)

    await monitor.sample_once()
    await monitor.sample_once()
    assert notices == ["record", "admission"]
    await monitor.sample_once()
    assert notices == ["record", "admission"] * 2


async def test_a_sample_that_raises_keeps_the_last_value_and_logs_once(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    answers: list[Any] = [ResourceSample(cpus_used=2.0), OSError("gone"), OSError("gone")]

    def sample() -> ResourceSample:
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    node = ledger(sample=sample)
    monitor = monitor_of(node, [], tmp_path)
    for _ in range(3):
        await monitor.sample_once()

    assert node.current().cpus_free == 6.0
    assert [record.message for record in caplog.records] == ["capacity sample failed"]


@pytest.mark.parametrize(
    "bad",
    [
        lambda: None,
        lambda: {"cpus_used": 1.0},
        lambda: ResourceSample(cpus_used=math.nan),
        lambda: ResourceSample(cpus_used="1"),  # type: ignore[arg-type]
        lambda: ResourceSample(memory_free_bytes=1.5),  # type: ignore[arg-type]
        lambda: ResourceSample(on_battery="no"),  # type: ignore[arg-type]
    ],
)
async def test_a_wrong_sample_keeps_the_last_value(
    bad: Any, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    answers = [lambda: ResourceSample(cpus_used=2.0), bad]
    node = ledger(sample=lambda: answers.pop(0)())
    monitor = monitor_of(node, [], tmp_path)

    await monitor.sample_once()
    await monitor.sample_once()

    assert node.current().cpus_free == 6.0
    assert [record.message for record in caplog.records] == ["capacity sample failed"]


def test_the_machine_reader_has_no_cpu_use_on_its_first_read(tmp_path: Path) -> None:
    previous: list[tuple[float, float]] = []

    first = read_machine(previous, tmp_path)
    second = read_machine(previous, tmp_path)

    assert first.cpus_used is None
    assert first.memory_free_bytes and first.disk_free_bytes
    assert first.disk_total_bytes and first.disk_total_bytes >= first.disk_free_bytes
    node = ledger()
    node.record(first)
    assert node.published().disk_total_bytes == first.disk_total_bytes
    assert second.cpus_used is None or second.cpus_used >= 0
