"""The graphics cards that Windows lists, of every vendor.

DXGI gives the name and the size of the memory, the counters of Windows give the memory that all
programs use, and the LUID of the adapter connects both. A LUID can change when the computer starts,
so the ID of a card comes from its place on the PCI bus.
"""

from __future__ import annotations

import ctypes
import re
import uuid
from ctypes import wintypes
from dataclasses import dataclass
from typing import Any

from stackemic.mesh.resources import MAX_CARD_TEXT, GraphicsCard

from .cards_linux import VENDORS

_windows: Any = ctypes  # ``WinDLL`` and ``WINFUNCTYPE`` exist only on Windows

_DXGI_FACTORY = "770aae78-f26f-4dba-a829-253c83d1b387"
_DXGI_NOT_FOUND = 0x887A0002
_DXGI_SOFTWARE = 2
_DXCORE_FACTORY = "78ee5945-c36e-4b13-a669-005dd11c0f06"
_DXCORE_ADAPTER = "f0db4c7f-fe5a-42a2-bd62-f2a6cf6fc83e"
_DXCORE_IS_INTEGRATED = 12
_KMT_ADAPTER_ADDRESS = 6
_PDH_LARGE = 0x400
_PDH_MORE_DATA = 0x800007D2
_NO_ADDRESS = 0xFFFF


class _Luid(ctypes.Structure):
    _fields_ = [("low", wintypes.DWORD), ("high", wintypes.LONG)]


class _AdapterDescription(ctypes.Structure):
    _fields_ = [
        ("name", ctypes.c_wchar * 128),
        ("vendor", wintypes.UINT),
        ("device", wintypes.UINT),
        ("subsystem", wintypes.UINT),
        ("revision", wintypes.UINT),
        ("dedicated", ctypes.c_size_t),
        ("dedicated_system", ctypes.c_size_t),
        ("shared", ctypes.c_size_t),
        ("luid", _Luid),
        ("flags", wintypes.UINT),
    ]


class _OpenAdapter(ctypes.Structure):
    _fields_ = [("luid", _Luid), ("handle", wintypes.UINT)]


class _AdapterQuery(ctypes.Structure):
    _fields_ = [
        ("handle", wintypes.UINT),
        ("kind", wintypes.UINT),
        ("data", ctypes.c_void_p),
        ("size", wintypes.UINT),
    ]


class _CounterItem(ctypes.Structure):
    _fields_ = [
        ("name", wintypes.LPWSTR),
        ("status", wintypes.DWORD),
        ("value", ctypes.c_longlong),
    ]


@dataclass(frozen=True)
class Adapter:
    """One adapter of DXGI. ``address`` is its PCI bus, device, and function."""

    name: str
    vendor: int
    device: int
    dedicated: int
    shared: int
    luid: tuple[int, int]  # high and low part
    software: bool = False
    address: tuple[int, int, int] | None = None
    integrated: bool | None = None


def _guid(text: str) -> Any:
    return ctypes.create_string_buffer(uuid.UUID(text).bytes_le, 16)


def _method(item: Any, index: int, result: Any, *types: Any) -> Any:
    """The method at ``index`` of the COM object ``item``."""

    table = ctypes.cast(item, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    function = _windows.WINFUNCTYPE(result, ctypes.c_void_p, *types)(table[index])
    return lambda *args: function(item, *args)


def _release(item: Any) -> None:
    if item:
        _method(item, 2, wintypes.ULONG)()


def _check(code: int, function: str) -> None:
    if code & 0xFFFFFFFF:
        raise OSError(f"{function} failed with 0x{code & 0xFFFFFFFF:08X}")


def _address(luid: _Luid) -> tuple[int, int, int] | None:
    """The place of the adapter on the PCI bus, or ``None`` when it has none."""

    library = _windows.WinDLL("gdi32")
    opened = _OpenAdapter(luid)
    if library.D3DKMTOpenAdapterFromLuid(ctypes.byref(opened)):
        return None
    try:
        place = (wintypes.UINT * 3)()
        query = _AdapterQuery(
            opened.handle,
            _KMT_ADAPTER_ADDRESS,
            ctypes.cast(place, ctypes.c_void_p),
            ctypes.sizeof(place),
        )
        if library.D3DKMTQueryAdapterInfo(ctypes.byref(query)) or place[1] >= _NO_ADDRESS:
            return None
        return place[0], place[1], place[2]
    finally:
        library.D3DKMTCloseAdapter(ctypes.byref(wintypes.UINT(opened.handle)))


def _integrated(luid: _Luid) -> bool | None:
    """Whether the adapter is a part of the processor; Windows before 10 2004 does not tell."""

    try:
        library = _windows.WinDLL("dxcore")
    except OSError:
        return None
    factory, adapter = ctypes.c_void_p(), ctypes.c_void_p()
    try:
        if library.DXCoreCreateAdapterFactory(_guid(_DXCORE_FACTORY), ctypes.byref(factory)):
            return None
        by_luid = _method(
            factory, 4, ctypes.c_long, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p
        )
        if by_luid(ctypes.byref(luid), _guid(_DXCORE_ADAPTER), ctypes.byref(adapter)):
            return None
        value = ctypes.c_bool()
        read = _method(adapter, 6, ctypes.c_long, wintypes.UINT, ctypes.c_size_t, ctypes.c_void_p)
        if read(_DXCORE_IS_INTEGRATED, ctypes.sizeof(value), ctypes.byref(value)):
            return None
        return bool(value.value)
    finally:
        _release(adapter)
        _release(factory)


def _adapters() -> list[Adapter]:
    factory = ctypes.c_void_p()
    _check(
        _windows.WinDLL("dxgi").CreateDXGIFactory1(_guid(_DXGI_FACTORY), ctypes.byref(factory)),
        "CreateDXGIFactory1",
    )
    found: list[Adapter] = []
    try:
        enumerate_adapter = _method(factory, 12, ctypes.c_long, wintypes.UINT, ctypes.c_void_p)
        while True:
            item = ctypes.c_void_p()
            code = enumerate_adapter(len(found), ctypes.byref(item))
            if code & 0xFFFFFFFF == _DXGI_NOT_FOUND:
                return found
            _check(code, "EnumAdapters1")
            try:
                text = _AdapterDescription()
                _check(
                    _method(item, 10, ctypes.c_long, ctypes.c_void_p)(ctypes.byref(text)),
                    "GetDesc1",
                )
            finally:
                _release(item)
            found.append(
                Adapter(
                    name=text.name,
                    vendor=text.vendor,
                    device=text.device,
                    dedicated=text.dedicated,
                    shared=text.shared,
                    luid=(text.luid.high & 0xFFFFFFFF, text.luid.low),
                    software=bool(text.flags & _DXGI_SOFTWARE),
                    address=_address(text.luid),
                    integrated=_integrated(text.luid),
                )
            )
    finally:
        _release(factory)


def _counter(library: Any, counter: Any) -> dict[tuple[int, int], int]:
    """The bytes of each adapter, by LUID."""

    size, count = wintypes.DWORD(0), wintypes.DWORD(0)
    read = library.PdhGetFormattedCounterArrayW
    code = read(counter, _PDH_LARGE, ctypes.byref(size), ctypes.byref(count), None)
    if code & 0xFFFFFFFF != _PDH_MORE_DATA:
        _check(code or -1, "PdhGetFormattedCounterArrayW")
    data = ctypes.create_string_buffer(size.value)
    _check(
        read(counter, _PDH_LARGE, ctypes.byref(size), ctypes.byref(count), data),
        "PdhGetFormattedCounterArrayW",
    )
    used: dict[tuple[int, int], int] = {}
    for item in ctypes.cast(data, ctypes.POINTER(_CounterItem))[: count.value]:
        match = re.match(r"luid_0x([0-9a-f]+)_0x([0-9a-f]+)_", item.name, re.IGNORECASE)
        if match and item.status in (0, 1):  # valid data, new data
            luid = int(match[1], 16), int(match[2], 16)
            used[luid] = used.get(luid, 0) + item.value
    return used


def _memory_in_use() -> tuple[dict[tuple[int, int], int], dict[tuple[int, int], int]]:
    """The dedicated and the shared memory that all programs use on each adapter."""

    library = _windows.WinDLL("pdh")
    query = ctypes.c_void_p()
    _check(library.PdhOpenQueryW(None, None, ctypes.byref(query)), "PdhOpenQueryW")
    try:
        counters = []
        for name in ("Dedicated Usage", "Shared Usage"):
            counter = ctypes.c_void_p()
            path = f"\\GPU Adapter Memory(*)\\{name}"
            # The English name works in each language of Windows.
            _check(
                library.PdhAddEnglishCounterW(query, path, None, ctypes.byref(counter)),
                "PdhAddEnglishCounterW",
            )
            counters.append(counter)
        _check(library.PdhCollectQueryData(query), "PdhCollectQueryData")
        dedicated, shared = (_counter(library, counter) for counter in counters)
        return dedicated, shared
    finally:
        library.PdhCloseQuery(query)


def _available() -> int:
    import psutil

    return int(psutil.virtual_memory().available)


def read_dxgi_cards() -> tuple[GraphicsCard, ...]:
    """Every adapter with a driver. Without its counters, the memory of a card is unknown."""

    adapters = [item for item in _adapters() if not item.software]
    if not adapters:
        return ()
    try:
        in_use = _memory_in_use()
    except OSError:
        in_use = {}, {}
    cards = []
    unplaced = 0
    for item in adapters:
        # The firmware can set a large part apart for the card. The machine does not see that part.
        shared = bool(item.integrated) and item.shared > item.dedicated
        total = item.shared if shared else item.dedicated
        used = in_use[shared].get(item.luid)
        free = None if used is None or not total else max(0, total - used)
        if shared and free is not None:
            free = min(free, _available())
        if item.address is not None:
            bus, device, function = item.address
            card_id = f"pci-{bus:02x}:{device:02x}.{function:x}"
        else:
            card_id = f"gpu-{item.vendor:04x}-{item.device:04x}-{unplaced}"
            unplaced += 1
        cards.append(
            GraphicsCard(
                id=card_id,
                name=item.name.strip()[:MAX_CARD_TEXT] or None,
                vendor=VENDORS.get(item.vendor),
                # A total alone would count as free.
                total_bytes=None if free is None else total,
                free_bytes=free,
                shared_memory=shared if item.integrated is not None else None,
            )
        )
    return tuple(cards)


__all__ = ["Adapter", "read_dxgi_cards"]
