"""The readers of the operating systems, with a fake kernel, a fake Windows, and a fake Mac."""

from __future__ import annotations

import plistlib
import struct
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from stackemic.mesh.resources import MAX_CARD_TEXT, GraphicsCard
from stackemic.runtime.network import cards, cards_linux, cards_windows
from stackemic.runtime.network.cards_windows import Adapter

GIB = 1024**3
PCI_IDS = """# a comment
1002  Advanced Micro Devices, Inc. [AMD/ATI]
\t13c0  Granite Ridge [Radeon Graphics]
\t\t1002 13c0  A subsystem
\t744c  Navi 31 [Radeon RX 7900 XTX]
8086  Intel Corporation
\t13c0  Not the AMD chip
\te20b  Battlemage G21 [Arc B580]
"""


@pytest.fixture(autouse=True)
def machine(monkeypatch: pytest.MonkeyPatch) -> None:
    memory = SimpleNamespace(available=20 * GIB, total=32 * GIB)
    monkeypatch.setitem(sys.modules, "psutil", SimpleNamespace(virtual_memory=lambda: memory))
    monkeypatch.setattr(cards, "_nvidia", SimpleNamespace(has_cards=True))


class Kernel:
    """A fake ``/sys``: ``add`` makes one PCI card with the files of its driver."""

    def __init__(self, root: Path) -> None:
        self.root = root
        (root / "drm").mkdir()

    def add(
        self, index: int, address: str, vendor: int, device: int, driver: str = "x", **files: Any
    ) -> None:
        place = self.root / "devices" / address
        (place / "drm" / f"renderD{128 + index}").mkdir(parents=True)
        (self.root / driver).mkdir(exist_ok=True)
        (place / "driver").symlink_to(self.root / driver)
        for name, value in {"vendor": hex(vendor), "device": hex(device), **files}.items():
            data = value if isinstance(value, bytes) else str(value).encode()
            (place / name).write_bytes(data)
        card = self.root / "drm" / f"card{index}"
        card.mkdir()
        (card / "device").symlink_to(place)
        (self.root / "drm" / f"card{index}-DP-1").mkdir()


@pytest.fixture
def kernel(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Kernel:
    (tmp_path / "pci.ids").write_text(PCI_IDS)
    monkeypatch.setattr(cards.sys, "platform", "linux")
    monkeypatch.setattr(cards_linux, "_DRM", tmp_path / "drm")
    monkeypatch.setattr(cards_linux, "_PCI_DATABASES", (tmp_path / "pci.ids",))
    cards_linux._name.cache_clear()
    return Kernel(tmp_path)


def amd(vram: int, used: int, gtt: int, metrics: int | None) -> dict[str, Any]:
    files: dict[str, Any] = {
        "mem_info_vram_total": vram * GIB,
        "mem_info_vram_used": used * GIB,
        "mem_info_gtt_total": gtt * GIB,
        "mem_info_gtt_used": 1 * GIB,
    }
    if metrics is not None:
        files["gpu_metrics"] = bytes([0x78, 0, metrics, 1])
    return files


def test_linux_lists_each_amd_card_with_the_memory_that_it_uses(kernel: Kernel) -> None:
    kernel.add(0, "0000:03:00.0", 0x1002, 0x744C, **amd(24, 4, 48, metrics=1))
    kernel.add(1, "0000:0d:00.0", 0x1002, 0x13C0, **amd(2, 1, 16, metrics=2))

    assert cards.read_linux_cards() == (
        GraphicsCard("pci-0000:03:00.0", "Radeon RX 7900 XTX", "amd", 24 * GIB, 20 * GIB, False),
        GraphicsCard("pci-0000:0d:00.0", "Radeon Graphics", "amd", 16 * GIB, 15 * GIB, True),
    )


def test_an_integrated_card_never_gives_more_than_the_machine_has(kernel: Kernel) -> None:
    kernel.add(0, "0000:0d:00.0", 0x1002, 0x13C0, **amd(2, 1, 48, metrics=3))

    (card,) = cards.read_linux_cards()

    assert (card.total_bytes, card.free_bytes) == (48 * GIB, 20 * GIB)


def test_a_large_part_that_the_firmware_set_apart_is_memory_of_the_card(kernel: Kernel) -> None:
    kernel.add(0, "0000:0d:00.0", 0x1002, 0x13C0, **amd(96, 6, 16, metrics=3))

    (card,) = cards.read_linux_cards()

    assert (card.total_bytes, card.free_bytes, card.shared_memory) == (96 * GIB, 90 * GIB, False)


@pytest.mark.parametrize("chips,shared", [({"mem_info_vram_vendor": "samsung"}, False), ({}, None)])
def test_an_amd_card_without_metrics_can_still_tell_its_kind(
    kernel: Kernel, chips: dict[str, str], shared: bool | None
) -> None:
    kernel.add(0, "0000:03:00.0", 0x1002, 0x744C, **amd(8, 1, 16, metrics=None), **chips)

    (card,) = cards.read_linux_cards()

    assert (card.free_bytes, card.shared_memory) == (7 * GIB, shared)


def test_a_card_that_does_not_tell_its_memory_stays_in_the_list(kernel: Kernel) -> None:
    kernel.add(0, "0000:03:00.0", 0x1002, 0x9999)
    kernel.add(1, "0000:04:00.0", 0x1ED5, 0x0222)

    assert cards.read_linux_cards() == (
        GraphicsCard("pci-0000:03:00.0", None, "amd", shared_memory=None),
        GraphicsCard("pci-0000:04:00.0", shared_memory=None),
    )


def test_an_output_without_a_render_node_is_not_a_card(kernel: Kernel) -> None:
    kernel.add(0, "0000:02:00.0", 0x1A03, 0x2000)
    (kernel.root / "devices/0000:02:00.0/drm/renderD128").rmdir()

    assert cards.read_linux_cards() == ()


@pytest.mark.parametrize("absent,count", [(True, 1), (False, 0)])
def test_the_kernel_lists_an_nvidia_card_only_without_its_library(
    kernel: Kernel, monkeypatch: pytest.MonkeyPatch, absent: bool, count: int
) -> None:
    monkeypatch.setattr(cards, "_nvidia", SimpleNamespace(has_cards=not absent))
    kernel.add(0, "0000:01:00.0", 0x10DE, 0x2D04)

    assert len(cards.read_linux_cards()) == count


def region(kind: int, total: int, second: int) -> bytes:
    return struct.pack("=HHIQQ64x", kind, 0, 0, total * GIB, second * GIB)


@pytest.mark.parametrize(
    "regions,memory",
    [
        ([(0, 32, 0), (1, 12, 3)], (12 * GIB, 9 * GIB, False)),
        ([(0, 32, 0), (1, 12, 0)], (None, None, False)),  # the driver hides the use
        ([(0, 16, 0)], (16 * GIB, 16 * GIB, True)),
        ([(0, 32, 0)], (32 * GIB, 20 * GIB, True)),
    ],
)
@pytest.mark.parametrize("driver", ["xe", "i915"])
def test_an_intel_card_gives_the_memory_of_its_driver(
    kernel: Kernel,
    monkeypatch: pytest.MonkeyPatch,
    driver: str,
    regions: list[tuple[int, int, int]],
    memory: Any,
) -> None:
    if driver == "xe":
        head, parse = struct.pack("=II", len(regions), 0), cards_linux._xe_parse
        data = head + b"".join(region(*item) for item in regions)
    else:  # it tells the free bytes, not the used ones
        head, parse = struct.pack("=I12x", len(regions)), cards_linux._i915_parse
        data = head + b"".join(region(kind, total, total - used) for kind, total, used in regions)
    monkeypatch.setitem(cards_linux._INTEL_DRIVERS, driver, lambda _node: parse(data))
    monkeypatch.setattr(cards_linux, "_RENDER_NODES", kernel.root)
    (kernel.root / "renderD128").touch()
    kernel.add(0, "0000:03:00.0", 0x8086, 0xE20B, driver)

    assert cards.read_linux_cards() == (
        GraphicsCard("pci-0000:03:00.0", "Arc B580", "intel", *memory),
    )


def test_an_intel_card_without_access_has_unknown_memory(
    kernel: Kernel, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cards_linux, "_RENDER_NODES", kernel.root / "nothing")
    kernel.add(0, "0000:03:00.0", 0x8086, 0xE20B, "xe")

    assert cards.read_linux_cards() == (
        GraphicsCard("pci-0000:03:00.0", "Arc B580", "intel", shared_memory=None),
    )


VEGA = Adapter(
    "Radeon RX Vega", 0x1002, 0x687F, 8 * GIB, 16 * GIB, (0, 0xC9CF), False, (9, 0, 0), False
)


def windows(
    monkeypatch: pytest.MonkeyPatch,
    *adapters: Adapter,
    dedicated: dict[tuple[int, int], int] | None = None,
    shared: dict[tuple[int, int], int] | None = None,
) -> tuple[GraphicsCard, ...]:
    def in_use() -> Any:
        if dedicated is None:
            raise OSError("no counter")
        return dedicated, shared or {}

    monkeypatch.setattr(cards.sys, "platform", "win32")
    monkeypatch.setattr(cards_windows, "_adapters", lambda: list(adapters))
    monkeypatch.setattr(cards_windows, "_memory_in_use", in_use)
    return cards.read_windows_cards()


def test_windows_lists_a_card_with_the_memory_of_all_programs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    software = Adapter("Basic Render", 0x1414, 0x8C, 0, 16 * GIB, (0, 1), software=True)

    found = windows(monkeypatch, VEGA, software, dedicated={VEGA.luid: GIB, (0, 1): 0})

    assert found == (GraphicsCard("pci-09:00.0", "Radeon RX Vega", "amd", 8 * GIB, 7 * GIB, False),)


@pytest.mark.parametrize("dedicated", [None, {(0, 5): GIB}])
def test_a_missing_counter_never_counts_as_free_memory(
    monkeypatch: pytest.MonkeyPatch, dedicated: Any
) -> None:
    (card,) = windows(monkeypatch, VEGA, dedicated=dedicated)

    assert (card.name, card.total_bytes, card.free_bytes) == ("Radeon RX Vega", None, None)


def test_a_windows_card_of_the_processor_uses_the_memory_of_the_machine(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    small = Adapter(
        "Arc Graphics", 0x8086, 0x7D55, GIB // 8, 16 * GIB, (0, 2), False, (0, 2, 0), True
    )
    large = Adapter(
        "Radeon 8060S", 0x1002, 0x1586, 96 * GIB, 16 * GIB, (0, 3), False, (5, 0, 0), True
    )

    found = windows(
        monkeypatch, small, large, dedicated={(0, 2): 0, (0, 3): 6 * GIB}, shared={(0, 2): 2 * GIB}
    )

    assert [(item.vendor, item.free_bytes, item.shared_memory) for item in found] == [
        ("intel", 14 * GIB, True),
        ("amd", 90 * GIB, False),
    ]


def test_equal_windows_cards_have_different_ids(monkeypatch: pytest.MonkeyPatch) -> None:
    def adapter(number: int, address: Any) -> Adapter:
        return Adapter("x" * 100, 0x1002, 0x687F, GIB, 0, (0, number), False, address, False)

    found = windows(
        monkeypatch, *(adapter(n, a) for n, a in enumerate([(3, 0, 0), (4, 0, 0), None, None]))
    )

    assert [item.id for item in found] == [
        "pci-03:00.0",
        "pci-04:00.0",
        "gpu-1002-687f-0",
        "gpu-1002-687f-1",
    ]
    assert found[0].name == "x" * MAX_CARD_TEXT


@pytest.mark.parametrize("absent,count", [(True, 1), (False, 0)])
def test_windows_lists_an_nvidia_card_only_without_its_library(
    monkeypatch: pytest.MonkeyPatch, absent: bool, count: int
) -> None:
    monkeypatch.setattr(cards, "_nvidia", SimpleNamespace(has_cards=not absent))
    card = Adapter("RTX", 0x10DE, 0x2D04, 16 * GIB, 0, (0, 9), False, (1, 0, 0), False)

    assert len(windows(monkeypatch, card, dedicated={(0, 9): 0})) == count


@pytest.mark.skipif(sys.platform != "win32", reason="calls the libraries of Windows")
def test_the_real_windows_libraries_answer() -> None:
    assert isinstance(cards_windows._adapters(), list)
    assert isinstance(cards.read_windows_cards(), tuple)


def test_an_intel_mac_lists_the_cards_of_its_drivers(monkeypatch: pytest.MonkeyPatch) -> None:
    entries = [
        {"IOClass": "IntelAccelerator", "PerformanceStatistics": {}},
        {
            "IOClass": "AMDRadeonX6000_AMDNavi14GraphicsAccelerator",
            "PerformanceStatistics": {"vramFreeBytes": 3 * GIB, "vramUsedBytes": GIB},
        },
    ]
    answer = SimpleNamespace(stdout=plistlib.dumps(entries))
    monkeypatch.setattr(cards.sys, "platform", "darwin")
    monkeypatch.setattr(cards.platform, "machine", lambda: "x86_64")
    monkeypatch.setattr(cards.subprocess, "run", lambda *_args, **_more: answer)

    assert cards.read_intel_mac_cards() == (
        GraphicsCard("mac-intel-0", vendor="intel", shared_memory=True),
        GraphicsCard("mac-amd-0", None, "amd", 4 * GIB, 3 * GIB),
    )

    answer.stdout = b""
    assert cards.read_intel_mac_cards() == ()


def test_each_reader_is_silent_on_another_system(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cards.sys, "platform", "freebsd14")

    assert all(
        read() == () for read in cards.DEFAULT_CARD_READERS if read is not cards.read_nvidia_cards
    )
