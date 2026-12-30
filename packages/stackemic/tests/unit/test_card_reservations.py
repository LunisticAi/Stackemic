"""Graphics memory in the capacity ledger: the free amount, the choice of a card, and the readers."""

from __future__ import annotations

import ctypes
import threading
import time
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from stackemic.mesh.resources import (
    MAX_CARDS,
    CapacityRefusal,
    GraphicsCard,
    JobDemand,
    NodeCapacity,
    ResourceSample,
)
from stackemic.runtime.network import cards as cards_module
from stackemic.runtime.network.capacity import CapacityGrant, CapacityLedger, CapacityMonitor

GIB = 1024**3


class Clock:
    now = 100.0

    def __call__(self) -> float:
        return self.now


def card(free: float | None, card_id: str = "a", total: float | None = 16, **more: Any):
    return GraphicsCard(
        id=card_id,
        total_bytes=None if total is None else int(total * GIB),
        free_bytes=None if free is None else int(free * GIB),
        **more,
    )


class Node:
    """A ledger with a clock and measurements that the test sets."""

    def __init__(self, *cards: GraphicsCard, **capacity: Any) -> None:
        self.clock = Clock()
        options: dict[str, Any] = {
            "max_cpus": 8.0,
            "max_memory_bytes": 64 * GIB,
            "gpu_slots": 2,
            "sample": ResourceSample,
            "card_readers": (tuple,),
            **capacity,
        }
        self.ledger = CapacityLedger(
            NodeCapacity(**options), slots_free=lambda: 1, clock=self.clock
        )
        self.measure(*cards)

    def measure(self, *cards: GraphicsCard, started: float | None = None) -> None:
        self.clock.now += 1
        self.ledger.record_cards(0, cards, started)

    def take(self, name: str, gigabytes: float, card_id: str | None = None, **more: Any) -> Any:
        demand = JobDemand(gpu_memory_bytes=int(gigabytes * GIB), **more)
        return self.ledger.take((name,), demand, card_id=card_id, tells_memory=True)

    def free(self, card_id: str = "a") -> float | None:
        cards = {item.id: item.free_bytes for item in self.ledger.current().cards or ()}
        value = cards[card_id]
        return None if value is None else value / GIB

    @property
    def memory(self) -> float:
        return (self.ledger.current().memory_free_bytes or 0) / GIB


def test_a_model_that_still_loads_keeps_its_memory_from_the_next_one() -> None:
    node = Node(card(11))  # other programs use 5 of 16 GiB

    assert node.take("A", 8) == CapacityGrant("a")
    refused = node.take("B", 8)
    assert refused == CapacityRefusal("not enough graphics memory", 3 * GIB)
    assert not refused

    node.ledger.free(("A",))
    assert node.take("B", 8) == CapacityGrant("a")


def test_no_memory_is_free_between_loaded_and_the_next_measurement() -> None:
    node = Node(card(16))
    node.take("A", 8)
    assert node.free() == 8

    node.clock.now += 1
    started_before = node.clock.now
    node.clock.now += 1
    node.ledger.loaded(("A",))
    assert node.free() == 8
    node.measure(card(9), started=started_before)  # it began before the end of the load
    assert node.free() == 1
    node.measure(card(8))
    assert node.free() == 8


def test_a_measurement_that_starts_at_the_same_time_does_not_show_the_memory() -> None:
    node = Node(card(16))
    node.take("A", 8)
    node.ledger.loaded(("A",))
    node.measure(card(8), started=node.clock.now)

    assert node.free() == 0


def test_the_part_that_is_not_in_use_yet_stays_pending() -> None:
    node = Node(card(11))
    node.take("A", 8)
    node.ledger.loaded(("A",), gpu_memory_bytes=6 * GIB)
    node.measure(card(5))
    assert node.free() == 3

    node.ledger.loaded(("A",))
    assert node.free() == 3
    node.measure(card(3))
    assert node.free() == 3


def test_a_card_without_a_measurement_gives_its_limit() -> None:
    node = Node(card(None))
    node.take("A", 6)
    assert node.free() == 10

    node.measure(card(None, total=None))
    assert node.free() is None
    assert node.take("B", 1) == CapacityRefusal("not enough graphics memory", None)


@pytest.mark.parametrize("limit", [10 * GIB, {"a": 10 * GIB, "other": GIB}])
def test_a_limit_keeps_a_part_of_the_card_for_other_programs(limit: Any) -> None:
    node = Node(card(16), max_gpu_memory_bytes=limit)

    assert node.free() == 10
    assert node.ledger.current().cards[0].total_bytes == 10 * GIB
    assert not node.take("A", 11)
    assert node.take("A", 10)


def test_two_cards_are_never_added() -> None:
    node = Node(card(8, "a"), card(8, "b"))

    assert node.take("A", 12) == CapacityRefusal("not enough graphics memory", 8 * GIB)


def test_the_smallest_card_that_fits_gives_the_memory() -> None:
    node = Node(card(16, "large"), card(9, "small"))

    assert node.take("A", 8).card_id == "small"
    assert node.take("B", 8).card_id == "large"
    assert (node.free("small"), node.free("large")) == (1, 8)


def test_a_demand_gets_a_card_of_its_vendor() -> None:
    node = Node(card(8, "amd", vendor="amd"), card(16, "nvidia", vendor="nvidia"))

    assert node.take("any", 2).card_id == "amd"
    assert node.take("cuda", 2, gpu_vendor="nvidia").card_id == "nvidia"
    assert node.take("big", 15, gpu_vendor="nvidia") == CapacityRefusal(
        "not enough graphics memory", 14 * GIB
    )
    assert node.take("arc", 1, gpu_vendor="intel") == CapacityRefusal(
        "this node has no graphics card of intel"
    )
    assert node.take("named", 1, "amd", gpu_vendor="nvidia").reason == (
        "no graphics card has the ID amd and the vendor nvidia"
    )


def test_a_running_job_never_counts_on_a_card_of_another_vendor() -> None:
    node = Node(card(16, "amd", vendor="amd"), card(4, "nvidia", vendor="nvidia"))
    demand = JobDemand(gpu_memory_bytes=8 * GIB, gpu_vendor="nvidia")

    node.ledger.reserve(("job",), demand)

    assert node.ledger.card_of(("job",)) == "nvidia"
    node.ledger.reserve(("other",), replace(demand, gpu_vendor="intel"))
    assert node.ledger.card_of(("other",)) is None


def test_a_card_with_its_own_memory_comes_before_a_shared_one() -> None:
    node = Node(card(4, "integrated", shared_memory=True), card(16, "own"))

    assert node.take("A", 3).card_id == "own"
    assert node.take("B", 3, "integrated").card_id == "integrated"
    node.take("C", 13)
    assert node.take("D", 1).card_id == "integrated"


def test_a_named_card_is_used_or_the_demand_is_refused() -> None:
    node = Node(card(16, "large"), card(9, "small"))

    assert node.take("A", 8, "large").card_id == "large"
    assert node.take("B", 9, "large") == CapacityRefusal("not enough graphics memory", 9 * GIB)
    assert node.take("B", 1, "gone").reason == "no graphics card has the ID gone"


def test_a_refusal_reserves_nothing_of_the_other_amounts() -> None:
    node = Node(card(8))
    before = node.ledger.current()

    assert not node.take("A", 9, cpus=1, memory_bytes=GIB, gpu=1)
    assert node.ledger.current() == before


@pytest.mark.parametrize(
    "demand,reason",
    [
        ({"memory_bytes": 65 * GIB}, "not enough memory"),
        ({"gpu": 3}, "no free GPU slot"),
    ],
)
def test_a_refusal_names_what_is_missing(demand: dict[str, Any], reason: str) -> None:
    node = Node(card(8))

    assert node.ledger.take(("x",), JobDemand(**demand)) == CapacityRefusal(reason, 8 * GIB)


def test_graphics_memory_needs_no_slot_and_a_slot_needs_no_graphics_memory() -> None:
    node = Node(card(8), gpu_slots=0)
    assert node.take("A", 4)
    assert not node.take("B", 4, gpu=1)

    slots = Node(gpu_slots=1)
    assert slots.ledger.try_reserve(("slot",), JobDemand(gpu=1))


def test_no_card_and_unknown_cards_are_different() -> None:
    node = Node()
    assert node.ledger.current().cards == ()
    assert node.take("A", 1).reason == "this node has no graphics card"

    unknown = CapacityLedger(
        NodeCapacity(max_memory_bytes=GIB, card_readers=(tuple, tuple)), slots_free=lambda: 1
    )
    unknown.record_cards(0, ())
    assert unknown.current().cards is None
    refused = unknown.take(("A",), JobDemand(gpu_memory_bytes=1))
    assert refused == CapacityRefusal("the graphics cards are not known", None)
    unknown.record_cards(1, ())
    assert unknown.current().cards == ()


def test_threads_never_pass_the_limit_of_a_card() -> None:
    node = Node(card(16, "a"), card(8, "b"))
    granted: list[str | None] = []
    start = threading.Barrier(40)
    free_cards = node.ledger._free_cards

    def slow(items: Any) -> Any:
        found = free_cards(items)
        time.sleep(0.0005)  # lets another thread in between the check and the reservation
        return found

    node.ledger._free_cards = slow  # type: ignore[method-assign]

    def reserve(index: int) -> None:
        start.wait()
        answer = node.take(str(index), 3)
        if answer:
            granted.append(answer.card_id)

    threads = [threading.Thread(target=reserve, args=(index,)) for index in range(40)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert (granted.count("a"), granted.count("b")) == (5, 2)


# ---- a job: admitted, then started under the same key


def test_a_started_job_keeps_the_card_of_its_admission() -> None:
    node = Node(card(16, "large"), card(9, "small"))
    demand = JobDemand(gpu_memory_bytes=8 * GIB)
    assert node.ledger.try_reserve(("job",), demand)
    node.measure(card(16, "large"), card(16, "small"))
    node.take("other", 4, "large")  # now "large" would be the better choice

    node.ledger.reserve(("job",), demand)

    assert node.ledger.card_of(("job",)) == "small"
    node.ledger.withdraw(("job",))
    assert node.ledger.card_of(("job",)) == "small"


def test_a_job_that_no_card_fits_counts_on_the_one_with_the_most_room() -> None:
    node = Node(card(4, "a"), card(6, "b"))
    node.ledger.reserve(("job",), JobDemand(gpu_memory_bytes=12 * GIB), local=True)

    assert node.ledger.card_of(("job",)) == "b"
    assert (node.free("a"), node.free("b")) == (4, 0)


def test_the_memory_of_a_running_job_is_never_pending() -> None:
    node = Node()
    node.ledger.reserve(("job",), JobDemand(memory_bytes=8 * GIB))
    node.ledger.record(ResourceSample(memory_free_bytes=56 * GIB))

    assert node.memory == 56


def test_the_memory_of_other_work_is_pending_until_it_is_loaded() -> None:
    node = Node()
    node.ledger.record(ResourceSample(memory_free_bytes=20 * GIB))
    node.take("A", 0, memory_bytes=12 * GIB)
    assert node.memory == 8

    node.ledger.loaded(("A",))
    node.clock.now += 1
    node.ledger.record(ResourceSample(memory_free_bytes=8 * GIB))
    assert node.memory == 8


# ---- a card that uses the memory of the machine


def shared(free: float) -> GraphicsCard:
    return card(free, total=64, shared_memory=True)


def test_a_shared_card_lowers_the_memory_of_the_machine_once() -> None:
    node = Node(shared(40))
    node.ledger.record(ResourceSample(memory_free_bytes=40 * GIB))

    node.take("A", 4)
    assert (node.free(), node.memory) == (36, 36)

    node.clock.now += 1
    node.ledger.loaded(("A",))
    node.measure(shared(36))
    assert (node.free(), node.memory) == (36, 36)
    node.ledger.record(ResourceSample(memory_free_bytes=36 * GIB))
    assert (node.free(), node.memory) == (36, 36)


def test_normal_memory_lowers_what_a_shared_card_gives() -> None:
    node = Node(shared(40))
    node.ledger.record(ResourceSample(memory_free_bytes=40 * GIB))
    node.take("A", 0, memory_bytes=10 * GIB)

    assert (node.free(), node.memory) == (30, 30)


def test_a_shared_card_gives_both_amounts_from_the_same_memory() -> None:
    node = Node(shared(40))
    node.ledger.record(ResourceSample(memory_free_bytes=40 * GIB))

    assert not node.take("A", 25, memory_bytes=16 * GIB)
    assert node.take("A", 25, memory_bytes=15 * GIB)
    assert (node.free(), node.memory) == (0, 0)


def test_the_limit_of_a_shared_card_does_not_limit_the_machine() -> None:
    node = Node(shared(40), max_gpu_memory_bytes=10 * GIB)
    node.ledger.record(ResourceSample(memory_free_bytes=40 * GIB))
    node.take("A", 4)

    assert (node.free(), node.memory) == (6, 36)


# ---- what the node publishes


def test_a_small_change_of_a_card_publishes_the_same_value() -> None:
    node = Node(card(10))
    first = node.ledger.published()
    for free in (10.7, 9.3, 10.2):
        node.measure(card(free))
        assert node.ledger.published() == first

    node.measure(card(9))
    assert node.ledger.published().cards == (card(9),)


def test_a_reservation_smaller_than_a_step_still_counts_on_the_node() -> None:
    node = Node(card(10))
    first = node.ledger.published()
    node.take("A", 0.5)

    assert node.ledger.published() == first
    assert node.free() == 9.5


def test_a_node_publishes_a_limited_number_of_cards() -> None:
    node = Node(*(card(1, f"c{index}") for index in range(MAX_CARDS + 4)))

    assert len(node.ledger.current().cards or ()) == MAX_CARDS


# ---- the monitor


def monitor_of(node: Node) -> CapacityMonitor:
    runtime: Any = SimpleNamespace(
        config=SimpleNamespace(heartbeat_interval_seconds=0.01, advertise={}),
        key_dir=Path(),
        peers=SimpleNamespace(resources_changed=lambda: None),
        admission_changed=lambda: None,
    )
    return CapacityMonitor(runtime, node.ledger)


async def test_a_reader_that_fails_keeps_its_last_cards_and_logs_once(
    caplog: pytest.LogCaptureFixture,
) -> None:
    answers: list[Any] = [(card(8),), OSError("gone"), ["not a card"], OSError("gone")]

    def reader() -> Any:
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    node = Node(card_readers=(reader, tuple), card_interval_seconds=1)
    monitor = monitor_of(node)
    for _ in range(4):
        await monitor.sample_once()
        node.clock.now += 1

    assert node.free() == 8
    assert [record.message for record in caplog.records] == ["card reader 'reader' failed"]


async def test_the_cards_are_read_at_their_own_interval_and_after_loaded() -> None:
    reads: list[float] = []
    node = Node(card_readers=(lambda: reads.append(node.clock.now) or (),))
    monitor = monitor_of(node)
    for _ in range(25):
        await monitor.sample_once()
        node.clock.now += 1
    assert len(reads) == 3

    monitor.refresh()
    await monitor.sample_once()
    assert len(reads) == 4


def test_the_first_reservation_measures_the_cards() -> None:
    reads: list[int] = []
    node = Node(card_readers=(lambda: reads.append(1) or (card(8),),))
    monitor = monitor_of(node)

    monitor.ensure_measured()
    monitor.ensure_measured()

    assert reads == [1]
    assert node.free() == 8


# ---- the readers


class FakeNvml:
    """The functions of the NVIDIA library that the reader calls."""

    def __init__(self, cards: list[tuple[str, str, int, int]], init: int = 0) -> None:
        self.cards, self.init, self.memory_code = cards, init, 0
        self.opened = 0

    def nvmlInit_v2(self) -> int:
        self.opened += 1
        return self.init

    def nvmlShutdown(self) -> int:
        return 0

    def nvmlDeviceGetCount_v2(self, count: Any) -> int:
        count._obj.value = len(self.cards)
        return 0

    def nvmlDeviceGetHandleByIndex_v2(self, index: Any, device: Any) -> int:
        device._obj.value = index.value + 1
        return 0

    def nvmlDeviceGetUUID(self, device: Any, text: Any, size: Any) -> int:
        text.value = self.cards[device.value - 1][0].encode()
        return 0

    def nvmlDeviceGetName(self, device: Any, text: Any, size: Any) -> int:
        text.value = self.cards[device.value - 1][1].encode()
        return 0

    def nvmlDeviceGetMemoryInfo(self, device: Any, memory: Any) -> int:
        if not self.memory_code:
            memory._obj.total, memory._obj.free = self.cards[device.value - 1][2:]
        return self.memory_code


def nvidia(monkeypatch: pytest.MonkeyPatch, library: Any) -> cards_module.NvidiaCards:
    monkeypatch.setattr(cards_module, "_load_nvml", lambda: library)
    return cards_module.NvidiaCards()


def test_the_nvidia_reader_gives_each_card(monkeypatch: pytest.MonkeyPatch) -> None:
    library = FakeNvml([("GPU-1", "RTX", 16, 9), ("GPU-2", "N" * 90, 8, 8)])
    reader = nvidia(monkeypatch, library)

    first, second = reader()
    assert first == GraphicsCard("GPU-1", "RTX", "nvidia", 16, 9)
    assert second.name == "N" * 64
    assert len(reader()) == 2
    assert library.opened == 1


@pytest.mark.parametrize("library", [None, FakeNvml([], init=9)])
def test_a_machine_without_the_nvidia_driver_has_no_card(
    monkeypatch: pytest.MonkeyPatch, library: Any
) -> None:
    assert nvidia(monkeypatch, library)() == ()


def test_the_nvidia_reader_remembers_whether_it_lists_the_cards(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    library = FakeNvml([("GPU-1", "RTX", 16, 9)])
    reader = nvidia(monkeypatch, library)
    assert not reader.has_cards
    reader()
    assert reader.has_cards

    library.memory_code = 15
    with pytest.raises(RuntimeError):
        reader()
    assert reader.has_cards  # the node keeps the last cards of this reader

    library.cards = []
    reader()
    assert not reader.has_cards


def test_an_nvidia_error_raises_and_the_next_read_opens_the_library_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    library = FakeNvml([("GPU-1", "RTX", 16, 9)])
    reader = nvidia(monkeypatch, library)
    library.memory_code = 15
    with pytest.raises(RuntimeError, match="nvmlDeviceGetMemoryInfo failed with NVML error 15"):
        reader()

    library.memory_code = 0
    assert reader()[0].free_bytes == 9
    assert library.opened == 2


def test_an_nvidia_card_that_does_not_tell_its_memory_is_unknown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    library = FakeNvml([("GPU-1", "RTX", 16, 9)])
    library.memory_code = 3

    (found,) = nvidia(monkeypatch, library)()
    assert (found.total_bytes, found.free_bytes) == (None, None)


@pytest.mark.parametrize("wired,total", [(0, 32 * GIB), (20 * 1024, 20 * GIB)])
def test_apple_silicon_has_one_card_with_the_memory_of_the_machine(
    monkeypatch: pytest.MonkeyPatch, wired: int, total: int
) -> None:
    import psutil

    def sysctl(name: str, value: Any) -> bool:
        value.value = wired if isinstance(value, ctypes.c_int) else b"Apple M4"
        return True

    monkeypatch.setattr(cards_module.sys, "platform", "darwin")
    monkeypatch.setattr(cards_module.platform, "machine", lambda: "arm64")
    monkeypatch.setattr(cards_module, "_sysctl", sysctl)
    monkeypatch.setattr(
        psutil, "virtual_memory", lambda: SimpleNamespace(total=32 * GIB, available=24 * GIB)
    )

    (found,) = cards_module.read_apple_cards()
    assert found == GraphicsCard(
        "apple-gpu-0", "Apple M4", "apple", total, min(24 * GIB, total), shared_memory=True
    )
    assert replace(found, shared_memory=False) != found


def test_another_machine_has_no_apple_card(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cards_module.sys, "platform", "linux")
    assert cards_module.read_apple_cards() == ()
