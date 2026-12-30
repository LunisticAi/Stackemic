"""The graphics cards of this machine, without a new dependency.

NVIDIA cards come from the library of their driver, and all other cards from the operating system. A
reader returns ``()`` when the machine has no such card, and raises when it cannot tell.
"""

from __future__ import annotations

import ctypes
import os
import platform
import plistlib
import subprocess
import sys
import threading
from typing import Any, Iterable

from stackemic.mesh.resources import MAX_BYTES, MAX_CARD_TEXT, CardReader, GraphicsCard

_NVML_NOT_SUPPORTED = 3
_NVML_DRIVER_NOT_LOADED = 9
_NVML_TEXT_BYTES = 96


class _NvmlMemory(ctypes.Structure):
    _fields_ = [
        ("total", ctypes.c_ulonglong),
        ("free", ctypes.c_ulonglong),
        ("used", ctypes.c_ulonglong),
    ]


def _load_nvml() -> Any:
    """The management library of the NVIDIA driver, or ``None`` when it is not installed."""

    if sys.platform == "darwin":
        return None
    names = ["libnvidia-ml.so.1"]
    if sys.platform == "win32":
        root = os.environ.get("SYSTEMROOT", r"C:\Windows")
        names = [os.path.join(root, "System32", "nvml.dll")]
    for name in names:
        try:
            return ctypes.CDLL(name)
        except OSError:
            continue
    return None


class _NvmlError(RuntimeError):
    def __init__(self, function: str, code: int) -> None:
        super().__init__(f"{function} failed with NVML error {code}")
        self.code = code


class NvidiaCards:
    """Reads the NVIDIA cards through the library of the driver; it starts no process.

    The library stays open between two reads, because opening it can take seconds. An error closes
    it, so that the next read opens it again, for example after an update of the driver.
    """

    def __init__(self) -> None:
        self._library: Any = None
        #: The last read that succeeded found a card. Another reader then leaves NVIDIA cards out.
        self.has_cards = False
        self._lock = threading.Lock()

    def _call(self, name: str, *args: Any) -> None:
        code = getattr(self._library, name)(*args)
        if code:
            raise _NvmlError(name, code)

    def __call__(self) -> tuple[GraphicsCard, ...]:
        with self._lock:
            if self._library is None and not self._open():
                self.has_cards = False
                return ()
            try:
                count = ctypes.c_uint()
                self._call("nvmlDeviceGetCount_v2", ctypes.byref(count))
                cards = tuple(self._card(index) for index in range(count.value))
                self.has_cards = bool(cards)
                return cards
            except _NvmlError:
                self._library.nvmlShutdown()
                self._library = None
                raise

    def _open(self) -> bool:
        self._library = _load_nvml()
        if self._library is None:
            return False
        try:
            self._call("nvmlInit_v2")
        except _NvmlError as error:
            self._library = None
            if error.code == _NVML_DRIVER_NOT_LOADED:
                return False
            raise
        return True

    def _text(self, name: str, device: ctypes.c_void_p) -> str:
        text = ctypes.create_string_buffer(_NVML_TEXT_BYTES)
        self._call(name, device, text, ctypes.c_uint(_NVML_TEXT_BYTES))
        return text.value.decode("utf-8", "replace")[:MAX_CARD_TEXT]

    def _card(self, index: int) -> GraphicsCard:
        device = ctypes.c_void_p()
        self._call("nvmlDeviceGetHandleByIndex_v2", ctypes.c_uint(index), ctypes.byref(device))
        memory = _NvmlMemory()
        known = True
        try:
            self._call("nvmlDeviceGetMemoryInfo", device, ctypes.byref(memory))
        except _NvmlError as error:
            if error.code != _NVML_NOT_SUPPORTED:
                raise
            known = False
        return GraphicsCard(
            id=self._text("nvmlDeviceGetUUID", device),
            name=self._text("nvmlDeviceGetName", device) or None,
            vendor="nvidia",
            total_bytes=memory.total if known else None,
            free_bytes=memory.free if known else None,
        )


def _sysctl(name: str, value: Any) -> bool:
    """Read the macOS setting ``name`` into the ctypes object ``value``."""

    size = ctypes.c_size_t(ctypes.sizeof(value))
    library = ctypes.CDLL(None)
    return not library.sysctlbyname(
        name.encode(), ctypes.byref(value), ctypes.byref(size), None, ctypes.c_size_t(0)
    )


def read_apple_cards() -> tuple[GraphicsCard, ...]:
    """The graphics part of Apple silicon, which uses the memory of the machine."""

    if sys.platform != "darwin" or platform.machine() != "arm64":
        return ()
    import psutil

    memory = psutil.virtual_memory()
    total = int(memory.total)
    wired = ctypes.c_int()
    # The limit that the owner of the machine set for graphics memory; 0 is the default of macOS.
    if _sysctl("iogpu.wired_limit_mb", wired) and wired.value > 0:
        total = min(total, wired.value * 1024**2)
    name = ctypes.create_string_buffer(MAX_CARD_TEXT)
    known = _sysctl("machdep.cpu.brand_string", name)
    return (
        GraphicsCard(
            id="apple-gpu-0",
            name=(name.value.decode("utf-8", "replace") or None) if known else None,
            vendor="apple",
            total_bytes=total,
            free_bytes=min(int(memory.available), total),
            shared_memory=True,
        ),
    )


_nvidia = NvidiaCards()


def read_nvidia_cards() -> tuple[GraphicsCard, ...]:
    """The NVIDIA cards of this machine, from the library of the driver."""

    return _nvidia()


def _without_known_cards(cards: Iterable[GraphicsCard]) -> tuple[GraphicsCard, ...]:
    """``cards`` without the NVIDIA cards that ``read_nvidia_cards`` lists with more detail."""

    return tuple(card for card in cards if card.vendor != "nvidia" or not _nvidia.has_cards)


def read_linux_cards() -> tuple[GraphicsCard, ...]:
    """The AMD, Intel, and other PCI cards of a Linux machine."""

    if sys.platform != "linux":
        return ()
    from .cards_linux import read_kernel_cards

    return _without_known_cards(read_kernel_cards())


def read_windows_cards() -> tuple[GraphicsCard, ...]:
    """The AMD, Intel, and other cards of a Windows machine."""

    if sys.platform != "win32":
        return ()
    from .cards_windows import read_dxgi_cards

    return _without_known_cards(read_dxgi_cards())


def read_intel_mac_cards() -> tuple[GraphicsCard, ...]:
    """The cards of a Mac with an Intel processor, as its graphics drivers describe them.

    Apple does not document these values. A card without them has unknown memory.
    """

    if sys.platform != "darwin" or platform.machine() == "arm64":
        return ()
    answer = subprocess.run(
        ["/usr/sbin/ioreg", "-a", "-r", "-d", "1", "-c", "IOAccelerator"],
        capture_output=True,
        check=True,
        timeout=10,
    ).stdout
    cards: list[GraphicsCard] = []
    for entry in plistlib.loads(answer) if answer.strip() else []:
        driver = f"{entry.get('IOClass', '')} {entry.get('CFBundleIdentifier', '')}".lower()
        vendor = next(
            (name for name, part in _MAC_DRIVERS.items() if part in driver),
            None,
        )
        measured = entry.get("PerformanceStatistics") or {}
        free, used = measured.get("vramFreeBytes"), measured.get("vramUsedBytes")
        known = all(
            isinstance(value, int) and 0 <= value <= MAX_BYTES // 2 for value in (free, used)
        )
        number = sum(card.vendor == vendor for card in cards)
        cards.append(
            GraphicsCard(
                id=f"mac-{vendor or 'gpu'}-{number}",
                vendor=vendor,
                total_bytes=free + used if known else None,
                free_bytes=free if known else None,
                shared_memory=vendor == "intel",
            )
        )
    return tuple(cards)


_MAC_DRIVERS = {"amd": "amd", "intel": "intel", "nvidia": "nv"}

#: NVIDIA comes first. The other readers leave its cards out when it answers.
DEFAULT_CARD_READERS: tuple[CardReader, ...] = (
    read_nvidia_cards,
    read_apple_cards,
    read_linux_cards,
    read_windows_cards,
    read_intel_mac_cards,
)


__all__ = [
    "DEFAULT_CARD_READERS",
    "NvidiaCards",
    "read_apple_cards",
    "read_intel_mac_cards",
    "read_linux_cards",
    "read_nvidia_cards",
    "read_windows_cards",
]
