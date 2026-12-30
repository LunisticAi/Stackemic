"""The graphics cards that the Linux kernel lists: AMD, Intel, and cards of any other vendor.

The name comes from the PCI database of the system. The memory comes from the driver: files for AMD,
and a query to the render node for Intel. A card whose memory cannot be read stays in the list with
unknown memory.
"""

from __future__ import annotations

import ctypes
import os
import re
import struct
from functools import lru_cache
from pathlib import Path

from stackemic.mesh.resources import MAX_CARD_TEXT, GraphicsCard

_DRM = Path("/sys/class/drm")
_RENDER_NODES = Path("/dev/dri")
_PCI_DATABASES = (Path("/usr/share/hwdata/pci.ids"), Path("/usr/share/misc/pci.ids"))
VENDORS = {0x1002: "amd", 0x10DE: "nvidia", 0x8086: "intel"}

# From the kernel headers xe_drm.h and i915_drm.h.
_XE_DEVICE_QUERY = 0xC0286440
_XE_QUERY = struct.Struct("=QIIQ16x")  # extensions, query, size, data
_XE_QUERY_MEMORY_REGIONS = 1
_I915_QUERY = 0xC0106479
_I915_QUERY_HEAD = struct.Struct("=IIQ")  # number of items, flags, items
_I915_QUERY_ITEM = struct.Struct("=QiIQ")  # query, length, flags, data
_I915_QUERY_MEMORY_REGIONS = 4
_REGION_BYTES = 88
_DEVICE_MEMORY = 1  # the class of a region on the card; 0 is the memory of the machine

#: Total and free bytes, and whether they are the memory of the machine.
Memory = tuple["int | None", "int | None", "bool | None"]


def _number(path: Path) -> int:
    return int(path.read_text(encoding="ascii").strip(), 0)


@lru_cache(maxsize=64)
def _name(vendor: int, device: int) -> str | None:
    """The product name in the PCI database, without the name of the chip before it."""

    for path in _PCI_DATABASES:
        try:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        inside = False
        for line in lines:
            if line[:1] not in ("\t", "#", ""):
                inside = line.startswith(f"{vendor:04x} ")
            elif inside and line.startswith(f"\t{device:04x} "):
                text = line[5:].strip()
                product = re.search(r"\[(.+)\]", text)
                return (product.group(1) if product else text)[:MAX_CARD_TEXT] or None
    return None


def _available() -> int:
    import psutil

    return int(psutil.virtual_memory().available)


def _amd_is_integrated(device: Path) -> bool | None:
    """Whether the card is a part of the processor: the driver gives it another metrics format."""

    try:
        with open(device / "gpu_metrics", "rb") as stream:
            return stream.read(4)[2] >= 2
    except (OSError, IndexError):
        # Only a card with its own memory chips has a vendor of them.
        return False if (device / "mem_info_vram_vendor").exists() else None


def _amd_memory(device: Path) -> Memory:
    total = _number(device / "mem_info_vram_total")
    used = _number(device / "mem_info_vram_used")
    integrated = _amd_is_integrated(device)
    if integrated:
        shared = _number(device / "mem_info_gtt_total")
        # The firmware can set a large part apart for the card. The machine does not see that part.
        if shared > total:
            free = shared - _number(device / "mem_info_gtt_used")
            return shared, max(0, min(free, _available())), True
    return total, max(0, total - used), None if integrated is None else False


def _xe_regions(node: int) -> list[tuple[int, int, int]]:
    """The class, the size, and the used bytes of each memory region of the driver ``xe``."""

    import fcntl

    query = bytearray(_XE_QUERY.pack(0, _XE_QUERY_MEMORY_REGIONS, 0, 0))
    fcntl.ioctl(node, _XE_DEVICE_QUERY, query)
    size = _XE_QUERY.unpack(query)[2]
    data = ctypes.create_string_buffer(size)
    query = bytearray(_XE_QUERY.pack(0, _XE_QUERY_MEMORY_REGIONS, size, ctypes.addressof(data)))
    fcntl.ioctl(node, _XE_DEVICE_QUERY, query)
    return _xe_parse(data.raw)


def _xe_parse(data: bytes) -> list[tuple[int, int, int]]:
    (count,) = struct.unpack_from("=I", data)
    regions = []
    for index in range(count):
        kind, total, used = struct.unpack_from("=H6xQQ", data, 8 + index * _REGION_BYTES)
        regions.append((kind, total, used))
    return regions


def _i915_regions(node: int) -> list[tuple[int, int, int]]:
    """The same for the older driver ``i915``."""

    import fcntl

    data = None
    size = 0
    for _ in range(2):  # the first call gives the size
        item = ctypes.create_string_buffer(
            _I915_QUERY_ITEM.pack(
                _I915_QUERY_MEMORY_REGIONS, size, 0, ctypes.addressof(data) if data else 0
            ),
            _I915_QUERY_ITEM.size,
        )
        fcntl.ioctl(
            node, _I915_QUERY, bytearray(_I915_QUERY_HEAD.pack(1, 0, ctypes.addressof(item)))
        )
        size = _I915_QUERY_ITEM.unpack(item.raw)[1]
        if size <= 0:
            raise OSError(-size, "the i915 driver does not list its memory")
        data = data or ctypes.create_string_buffer(size)
    assert data is not None
    return _i915_parse(data.raw)


def _i915_parse(data: bytes) -> list[tuple[int, int, int]]:
    (count,) = struct.unpack_from("=I", data)
    regions = []
    for index in range(count):
        kind, total, free = struct.unpack_from("=H6xQQ", data, 16 + index * _REGION_BYTES)
        regions.append((kind, total, max(0, total - free)))
    return regions


_INTEL_DRIVERS = {"xe": _xe_regions, "i915": _i915_regions}


def _intel_memory(device: Path) -> Memory:
    read = _INTEL_DRIVERS.get(os.path.basename(os.path.realpath(device / "driver")))
    render_node = _render_node(device)
    if read is None or render_node is None:
        return None, None, None
    node = os.open(_RENDER_NODES / render_node, os.O_RDWR | os.O_CLOEXEC)
    try:
        regions = read(node)
    finally:
        os.close(node)
    own = [(total, used) for kind, total, used in regions if kind == _DEVICE_MEMORY]
    if not own:
        total = sum(total for _kind, total, _used in regions)
        return total, min(_available(), total), True
    if not all(used for _total, used in own):
        # The driver itself uses some memory, so 0 means that it hides the use from this process.
        return None, None, False
    total = sum(total for total, _used in own)
    return total, max(0, total - sum(used for _total, used in own)), False


_MEMORY = {"amd": _amd_memory, "intel": _intel_memory}


def _render_node(device: Path) -> str | None:
    return next((path.name for path in sorted((device / "drm").glob("renderD*"))), None)


def read_kernel_cards() -> tuple[GraphicsCard, ...]:
    """Every PCI card that can compute; a card that only shows a picture has no render node."""

    cards = []
    for entry in sorted(_DRM.glob("card*")):
        device = entry / "device"
        if not re.fullmatch(r"card\d+", entry.name) or _render_node(device) is None:
            continue
        try:
            vendor_id, device_id = _number(device / "vendor"), _number(device / "device")
        except (OSError, ValueError):
            continue  # not on the PCI bus, or removed just now
        vendor = VENDORS.get(vendor_id)
        memory: Memory = (None, None, None)
        if vendor in _MEMORY:
            try:
                memory = _MEMORY[vendor](device)
            except (OSError, ValueError, struct.error):
                pass
        cards.append(
            GraphicsCard(
                id=f"pci-{os.path.basename(os.path.realpath(device))}",
                name=_name(vendor_id, device_id),
                vendor=vendor,
                total_bytes=memory[0],
                free_bytes=memory[1],
                shared_memory=memory[2],
            )
        )
    return tuple(cards)


__all__ = ["VENDORS", "read_kernel_cards"]
