"""The disk activity of this machine, from fake counters, a fake platform, and a fake clock."""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from stackemic.mesh.resources import NodeCapacity, NodeResources, ResourceSample
from stackemic.runtime.network import DiskActivity, disks
from stackemic.runtime.network.capacity import CapacityLedger, CapacityMonitor, read_machine


class Machine:
    """Fake disk counters and clock: ``disks`` maps a name to its counter fields."""

    def __init__(self) -> None:
        self.now = 100.0
        self.disks: Any = {}
        self.error: Exception | None = None

    def counters(self, perdisk: bool) -> Any:
        assert perdisk
        if self.error is not None:
            raise self.error
        if self.disks is None:
            return None
        return {name: SimpleNamespace(**values) for name, values in self.disks.items()}

    def activity(self) -> DiskActivity:
        return DiskActivity(clock=lambda: self.now)


@pytest.fixture
def machine(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Machine:
    fake = Machine()
    monkeypatch.setitem(sys.modules, "psutil", SimpleNamespace(disk_io_counters=fake.counters))
    monkeypatch.setattr(disks.sys, "platform", "linux")
    for name in ("sda", "nvme0n1"):
        (tmp_path / name / "device").mkdir(parents=True)
    for name in ("sda1", "loop0", "zram0", "dm-0"):
        (tmp_path / name).mkdir()
    monkeypatch.setattr(disks, "_BLOCK", tmp_path)
    return fake


def busy(**values: float) -> dict[str, dict[str, float]]:
    return {name: {"busy_time": value} for name, value in values.items()}


def read(machine: Machine, activity: DiskActivity, counters: Any, seconds: float = 2.0) -> Any:
    machine.disks = counters
    machine.now += seconds
    return activity()


def test_the_first_reading_is_not_known(machine: Machine) -> None:
    assert read(machine, machine.activity(), busy(sda=500)) is None


def test_the_value_is_that_of_the_busiest_disk(machine: Machine) -> None:
    activity = machine.activity()
    read(machine, activity, busy(sda=1000, nvme0n1=5000))
    assert read(machine, activity, busy(sda=1200, nvme0n1=6000)) == 0.5
    assert read(machine, activity, busy(sda=1600, nvme0n1=6000)) == 0.2


def test_only_whole_physical_disks_count(machine: Machine) -> None:
    activity = machine.activity()
    other = {"sda1": 0, "loop0": 0, "zram0": 0, "dm-0": 0}
    read(machine, activity, busy(sda=0, **other))
    assert read(machine, activity, busy(sda=200, **{name: 2000 for name in other})) == 0.1


def test_the_value_is_at_most_one(machine: Machine) -> None:
    activity = machine.activity()
    read(machine, activity, busy(sda=0))
    assert read(machine, activity, busy(sda=9000)) == 1.0


def test_linux_does_not_use_the_operation_times(machine: Machine) -> None:
    activity = machine.activity()
    for total in (0, 8000):
        value = read(
            machine,
            activity,
            {"sda": {"busy_time": total / 10, "read_time": total, "write_time": total}},
        )
    assert value == 0.4


def test_macos_uses_the_sum_of_the_operation_times(
    machine: Machine, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(disks.sys, "platform", "darwin")
    activity = machine.activity()
    read(machine, activity, {"disk0": {"read_time": 100, "write_time": 100}})
    assert read(machine, activity, {"disk0": {"read_time": 150, "write_time": 130}}) == 0.04
    assert read(machine, activity, {"disk0": {"read_time": 3150, "write_time": 3130}}) == 1.0


@pytest.fixture
def windows(machine: Machine, monkeypatch: pytest.MonkeyPatch) -> Machine:
    """``disks`` maps a name to its idle milliseconds, or to the error of its reading."""

    def idle(name: str) -> float:
        value = machine.disks[name]
        if isinstance(value, Exception):
            raise value
        return value

    def counters(perdisk: bool) -> Any:
        assert perdisk
        if machine.error is not None:
            raise machine.error
        return dict.fromkeys(machine.disks)

    monkeypatch.setattr(disks.sys, "platform", "win32")
    monkeypatch.setitem(sys.modules, "psutil", SimpleNamespace(disk_io_counters=counters))
    monkeypatch.setattr(disks, "_idle_time", idle)
    return machine


def test_windows_counts_the_time_that_is_not_idle(windows: Machine) -> None:
    activity = windows.activity()
    assert read(windows, activity, {"PhysicalDrive0": 9000, "PhysicalDrive1": 500}) is None
    value = read(windows, activity, {"PhysicalDrive0": 11_000, "PhysicalDrive1": 2000})
    assert value == pytest.approx(0.25)
    value = read(windows, activity, {"PhysicalDrive0": 11_000, "PhysicalDrive1": 4000})
    assert value == pytest.approx(1.0)


def test_windows_never_gives_a_value_outside_its_range(windows: Machine) -> None:
    activity = windows.activity()
    read(windows, activity, {"PhysicalDrive0": 5000})
    assert read(windows, activity, {"PhysicalDrive0": 7001}) == 0.0
    assert read(windows, activity, {"PhysicalDrive0": 10}) == 1.0  # the counter started again


def test_a_windows_disk_that_appears_disappears_or_fails_is_left_out(windows: Machine) -> None:
    activity = windows.activity()
    gone = OSError("gone")
    read(windows, activity, {"PhysicalDrive0": 0})
    value = read(windows, activity, {"PhysicalDrive0": 1000, "PhysicalDrive1": 0})
    assert value == pytest.approx(0.5)
    value = read(windows, activity, {"PhysicalDrive0": gone, "PhysicalDrive1": 1800})
    assert value == pytest.approx(0.1)
    assert read(windows, activity, {"PhysicalDrive0": gone, "PhysicalDrive1": gone}) is None
    windows.error = RuntimeError("no counters")
    assert read(windows, activity, {"PhysicalDrive0": 0}) is None


@pytest.mark.skipif(sys.platform != "win32", reason="reads the disks of a Windows computer")
def test_a_real_windows_disk_tells_its_use(tmp_path: Path) -> None:
    activity = DiskActivity()
    activity()
    (tmp_path / "data").write_bytes(b"x" * 1_000_000)
    disks.time.sleep(0.2)
    value = activity()
    assert value is not None and 0.0 <= value <= 1.0


def test_another_system_does_not_know(machine: Machine, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(disks.sys, "platform", "freebsd14")
    activity = machine.activity()
    assert read(machine, activity, busy(sda=0)) is None
    assert read(machine, activity, busy(sda=500)) is None


def test_a_disk_that_appears_or_disappears_is_ignored_once(machine: Machine) -> None:
    activity = machine.activity()
    read(machine, activity, busy(sda=0))
    assert read(machine, activity, busy(sda=200, nvme0n1=90_000)) == 0.1
    assert read(machine, activity, busy(nvme0n1=90_600)) == 0.3
    assert read(machine, activity, busy(sda=999_999)) is None


def test_a_counter_that_went_backwards_counts_as_zero(machine: Machine) -> None:
    activity = machine.activity()
    read(machine, activity, busy(sda=5000, nvme0n1=0))
    assert read(machine, activity, busy(sda=10, nvme0n1=200)) == 0.1
    assert read(machine, activity, busy(sda=10, nvme0n1=100)) == 0.0


def test_no_elapsed_time_is_not_known(machine: Machine) -> None:
    activity = machine.activity()
    read(machine, activity, busy(sda=0))
    assert read(machine, activity, busy(sda=10), seconds=0.0) is None


@pytest.mark.parametrize("counters", [None, {}, busy(loop0=1)])
def test_a_machine_without_disks_does_not_know(machine: Machine, counters: Any) -> None:
    activity = machine.activity()
    assert read(machine, activity, counters) is None
    assert read(machine, activity, counters) is None


@pytest.mark.parametrize("error", [OSError("gone"), RuntimeError("no counters")])
def test_a_read_error_is_not_known(machine: Machine, error: Exception) -> None:
    activity = machine.activity()
    read(machine, activity, busy(sda=0))
    machine.error = error
    assert read(machine, activity, busy(sda=100)) is None
    machine.error = None
    assert read(machine, activity, busy(sda=400)) == 0.1


@pytest.mark.parametrize("value", [1.01, -0.1, float("nan"), True, "0.5"])
def test_an_invalid_value_is_refused(value: Any) -> None:
    with pytest.raises(ValueError):
        ResourceSample(disk_busy=value)
    assert NodeResources.from_wire({"disk_busy": value}).disk_busy is None


@pytest.mark.parametrize("value", [None, 0.0, 0.4, 1.0])
def test_the_value_makes_a_wire_round_trip(value: float | None) -> None:
    resources = NodeResources(disk_busy=value)
    assert ResourceSample(disk_busy=value).disk_busy == value
    assert NodeResources.from_wire(resources.to_wire()) == resources


def ledger() -> CapacityLedger:
    return CapacityLedger(NodeCapacity(card_readers=()), slots_free=lambda: 1)


def test_the_published_value_moves_only_by_a_full_step() -> None:
    node = ledger()
    node.record(ResourceSample(disk_busy=0.50))
    assert node.published().disk_busy == 0.50
    node.record(ResourceSample(disk_busy=0.53))
    assert node.current().disk_busy == 0.53
    assert node.published().disk_busy == 0.50
    node.record(ResourceSample(disk_busy=0.55))
    assert node.published().disk_busy == 0.55
    node.record(ResourceSample())
    assert node.published().disk_busy is None


def test_the_machine_reader_reads_the_disk_only_with_a_disk_activity(
    tmp_path: Path,
) -> None:
    assert read_machine([], tmp_path).disk_busy is None
    assert read_machine([], tmp_path, disk=lambda: 0.25).disk_busy == 0.25


async def test_the_monitor_fills_the_value_with_one_instance(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    created: list[object] = []

    class Fake:
        def __init__(self) -> None:
            created.append(self)
            self.values = iter([None, 0.7])

        def __call__(self) -> float | None:
            return next(self.values)

    monkeypatch.setattr("stackemic.runtime.network.capacity.DiskActivity", Fake)
    runtime: Any = SimpleNamespace(
        config=SimpleNamespace(heartbeat_interval_seconds=0.01, advertise={}),
        key_dir=tmp_path,
        peers=SimpleNamespace(resources_changed=lambda: None),
        admission_changed=lambda: None,
    )
    node = ledger()
    monitor = CapacityMonitor(runtime, node)

    await monitor.sample_once()
    await monitor.sample_once()

    assert node.current().disk_busy == 0.7
    assert len(created) == 1
