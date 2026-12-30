"""What is free on this node: the reservations of its jobs and the measurements of its machine."""

from __future__ import annotations

import asyncio
import copy
import logging
import os
import threading
import time
from dataclasses import dataclass, field, replace
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Iterable, Literal

from stackemic.mesh.errors import NetworkError
from stackemic.mesh.resources import (
    MAX_CARDS,
    CapacityRefusal,
    CardReader,
    GraphicsCard,
    JobDemand,
    NodeCapacity,
    NodeResources,
    ResourceSample,
    dedicated_first,
)

from .cards import DEFAULT_CARD_READERS
from .disks import DiskActivity

if TYPE_CHECKING:
    from .runtime import NetworkRuntime

logger = logging.getLogger("stackemic.network.capacity")

_GIB = 1024**3

#: How long an early measurement waits, so that calls that come together share one, and the CPU load
#: is not measured over a few milliseconds.
REFRESH_DELAY_SECONDS = 0.25


def _waiting(resource: str) -> float | None:
    """The "some avg10" share of ``/proc/pressure/<resource>``, in percent, where it exists."""

    try:
        with open(f"/proc/pressure/{resource}", encoding="ascii") as stream:
            some = stream.readline().split()
        return float(dict(part.split("=") for part in some[1:])["avg10"])
    except (OSError, KeyError, ValueError):
        return None


def read_machine(
    previous: list[tuple[float, float]],
    path: str | Path,
    *,
    disk: Callable[[], float | None] | None = None,
) -> ResourceSample:
    """Measure this machine. ``previous`` keeps the CPU times of the last call; start with ``[]``.

    ``disk`` is one ``DiskActivity`` for all calls; without it, ``disk_busy`` is not known.
    """

    import psutil  # only a node with a capacity needs it: the core runs without it

    times = psutil.cpu_times()
    # Linux counts guest time in ``user`` and ``nice`` too.
    total = sum(times) - getattr(times, "guest", 0.0) - getattr(times, "guest_nice", 0.0)
    busy = total - times.idle - getattr(times, "iowait", 0.0)
    used: float | None = None
    if previous:
        last_total, last_busy = previous[0]
        if total > last_total:
            share = (busy - last_busy) / (total - last_total)
            used = min(max(share, 0.0), 1.0) * (psutil.cpu_count() or 1)
    previous[:] = [(total, busy)]

    on_battery: bool | None = None
    sensors = getattr(psutil, "sensors_battery", None)
    if sensors is not None:
        battery = sensors()
        if battery is None:
            on_battery = False
        elif battery.power_plugged is not None:
            on_battery = not battery.power_plugged

    disk_space = psutil.disk_usage(os.fspath(path))
    return ResourceSample(
        cpus_used=used,
        memory_free_bytes=psutil.virtual_memory().available,
        disk_total_bytes=disk_space.total,
        disk_free_bytes=disk_space.free,
        disk_busy=None if disk is None else disk(),
        cpu_waiting=_waiting("cpu"),
        memory_waiting=_waiting("memory"),
        on_battery=on_battery,
    )


#: The reading of the machine, of the card of a reservation, and of a card with shared memory.
_Measurement = Literal["machine", "card", "shared"]


@dataclass
class _Reservation:
    demand: JobDemand
    #: A job that runs on this node: the node is not calm while one exists.
    local: bool
    #: The work runs; otherwise it is admitted and not yet started.
    running: bool
    #: The card that gives the graphics memory, and whether it uses the memory of the machine.
    card_id: str | None = None
    shared: bool = False
    #: The owner tells when ``memory_bytes`` is in use, so it is pending until then. Graphics
    #: memory is always pending until its owner tells it.
    tells_memory: bool = False
    #: The last ``loaded()``: its time, and the bytes of memory and graphics memory in use.
    told: tuple[float, int, int] | None = None
    #: The bytes in use that each measurement shows, as (memory, graphics memory).
    shown: dict[str, tuple[int, int]] = field(default_factory=dict)

    @property
    def machine_bytes(self) -> int:
        """What the reservation takes from the memory of the machine."""

        shared = self.demand.gpu_memory_bytes if self.shared else 0
        return self.demand.memory_bytes + shared

    def pending(self, measurement: _Measurement) -> tuple[int, int]:
        """The bytes of memory and graphics memory that ``measurement`` does not show yet."""

        memory, graphics = self.shown.get(measurement, (0, 0))
        return (
            self.demand.memory_bytes - memory if self.tells_memory else 0,
            self.demand.gpu_memory_bytes - graphics,
        )

    def measured(self, measurement: _Measurement, started: float) -> None:
        if self.told is not None and self.told[0] < started:
            self.shown[measurement] = self.told[1:]


@dataclass(frozen=True)
class CapacityGrant:
    """An accepted reservation, with the card that gives its graphics memory."""

    card_id: str | None = None


def _machine_memory() -> int:
    import psutil

    return int(psutil.virtual_memory().total)


def _copy_of(function: Callable[[], Any]) -> Any:
    return copy.deepcopy(function())


def _kept_cards(last: NodeResources, current: NodeResources) -> tuple[GraphicsCard, ...] | None:
    """The current cards; one that moved by less than 5 % of its total keeps its last value."""

    if current.cards is None:
        return None
    before = {card.id: card.free_bytes for card in last.cards or ()}
    cards = []
    for card in current.cards:
        free = before.get(card.id)
        if (
            free is not None
            and card.free_bytes is not None
            and card.total_bytes
            and free <= card.total_bytes
            and abs(card.free_bytes - free) < 0.05 * card.total_bytes
        ):
            card = replace(card, free_bytes=free)
        cards.append(card)
    return tuple(cards)


def _cards_of(reader: CardReader) -> tuple[GraphicsCard, ...]:
    cards = tuple(reader())
    for card in cards:
        if not isinstance(card, GraphicsCard):
            raise TypeError(f"a card reader must return GraphicsCard values, not {card!r}")
    return cards


class CapacityLedger:
    """The reservations on this node, and what is free beside them and the measured load."""

    def __init__(
        self,
        capacity: NodeCapacity,
        *,
        slots_free: Callable[[], int],
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.capacity = capacity
        self._slots_free = slots_free
        self._clock = clock
        self._cpus = float(capacity.max_cpus or os.cpu_count() or 1)
        # What ``cpus_used`` is a part of: the machine reader measures the whole machine, and a
        # source of the application measures the CPUs that jobs may use.
        self._measured_cpus = float(os.cpu_count() or 1) if capacity.sample is None else self._cpus
        self._memory = capacity.max_memory_bytes or _machine_memory()
        self._lock = threading.Lock()
        self._entries: dict[tuple[str, ...], _Reservation] = {}
        self._sample = ResourceSample()
        self.card_readers: tuple[CardReader, ...] = (
            DEFAULT_CARD_READERS if capacity.card_readers is None else capacity.card_readers
        )
        # The last cards of each reader, by its position; a reader that never succeeded has none.
        self._cards: dict[int, tuple[GraphicsCard, ...]] = {}
        #: A reservation on a card ended after the last reading, which can still show its memory.
        self.card_was_freed = False
        self._calm_since: float | None = None
        self._published: NodeResources | None = None

    def now(self) -> float:
        return self._clock()

    def _others(self, key: tuple[str, ...] | None = None) -> list[_Reservation]:
        return [item for held, item in self._entries.items() if held != key]

    @staticmethod
    def _reserved(items: Iterable[_Reservation]) -> JobDemand:
        demands = [item.demand for item in items]
        return JobDemand(
            cpus=sum(demand.cpus for demand in demands),
            gpu=sum(demand.gpu for demand in demands),
        )

    def _free_cpus(self, reserved: JobDemand) -> float:
        # A running job is in both numbers, so they are never added.
        free = self._cpus - reserved.cpus
        if self._sample.cpus_used is not None:
            free = min(free, self._measured_cpus - self._sample.cpus_used)
        return max(0.0, free)

    def _free_memory(self, items: list[_Reservation]) -> int:
        free = self._memory - sum(item.machine_bytes for item in items)
        measured = self._sample.memory_free_bytes
        if measured is not None:
            for item in items:
                memory, graphics = item.pending("machine")
                measured -= memory + (graphics if item.shared else 0)
            free = min(free, measured)
        return max(0, free)

    def _known_cards(self) -> tuple[GraphicsCard, ...] | None:
        """The last measured cards, or ``None`` while a reader without an answer can have one."""

        cards: dict[str, GraphicsCard] = {}
        for index in sorted(self._cards):
            for card in self._cards[index]:
                cards.setdefault(card.id, card)
        if not cards and len(self._cards) < len(self.card_readers):
            return None
        return tuple(cards.values())

    def _free_cards(self, items: list[_Reservation]) -> tuple[GraphicsCard, ...] | None:
        """The cards with what reservations may use of them, and what is free of that."""

        known = self._known_cards()
        if known is None:
            return None
        cards = []
        for card in known:
            limit = self.capacity.card_limit(card)
            own = [item for item in items if item.card_id == card.id]
            views = []
            if limit is not None:
                views.append(limit - sum(item.demand.gpu_memory_bytes for item in own))
            if card.free_bytes is not None:
                pending = sum(item.pending("card")[1] for item in own)
                if card.shared_memory:
                    pending += sum(item.pending("shared")[0] for item in items)
                views.append(card.free_bytes - pending)
            if card.shared_memory:
                views.append(self._free_memory(items))
            cards.append(
                replace(card, total_bytes=limit, free_bytes=max(0, min(views)) if views else None)
            )
        return tuple(cards)

    def _fitting(
        self, items: list[_Reservation], demand: JobDemand, card_id: str | None = None
    ) -> GraphicsCard | None:
        """The card with the least free memory that fits, so that large room stays in one piece.

        A card that uses the memory of the machine comes after every other card.
        """

        view = NodeResources(
            memory_free_bytes=self._free_memory(items), cards=self._free_cards(items)
        )
        fitting = [
            card for card in view.fitting_cards(demand) if card_id is None or card.id == card_id
        ]
        return min(dedicated_first(fitting), key=lambda card: card.free_bytes or 0, default=None)

    def _refusal(
        self, items: list[_Reservation], demand: JobDemand, card_id: str | None
    ) -> CapacityRefusal | GraphicsCard | None:
        """Why ``demand`` does not fit beside ``items``, else the card that gives its memory."""

        reserved = self._reserved(items)
        used = self._sample.cpus_used
        # A node without a reservation that is mostly idle takes any CPU demand.
        idle = not items and (used is None or used <= self._measured_cpus / 2)
        cards = self._free_cards(items)
        wanted = [card for card in cards or () if demand.accepts(card)]
        reason = None
        if demand.cpus > self._free_cpus(reserved) and not idle:
            reason = "not enough CPU"
        elif demand.memory_bytes > self._free_memory(items):
            reason = "not enough memory"
        elif demand.gpu > self.capacity.gpu_slots - reserved.gpu:
            reason = "no free GPU slot"
        elif demand.gpu_memory_bytes:
            card = self._fitting(items, demand, card_id)
            if card is not None:
                return card
            if cards is None:
                reason = "the graphics cards are not known"
            elif not cards:
                reason = "this node has no graphics card"
            elif not wanted:
                reason = f"this node has no graphics card of {demand.gpu_vendor}"
            elif card_id is not None and all(item.id != card_id for item in wanted):
                reason = f"no graphics card has the ID {card_id}"
                if demand.gpu_vendor is not None:
                    reason += f" and the vendor {demand.gpu_vendor}"
            else:
                reason = "not enough graphics memory"
        if reason is None:
            return None
        free = [card.free_bytes for card in wanted if card.free_bytes is not None]
        return CapacityRefusal(reason, max(free, default=None))

    def take(
        self,
        key: tuple[str, ...],
        demand: JobDemand,
        *,
        card_id: str | None = None,
        tells_memory: bool = False,
    ) -> CapacityGrant | CapacityRefusal:
        """Reserve all of ``demand`` under ``key``, or nothing and say why.

        With ``tells_memory``, the owner calls ``loaded()`` for ``memory_bytes`` too.
        """

        with self._lock:
            answer = self._refusal(self._others(key), demand, card_id)
            if isinstance(answer, CapacityRefusal):
                return answer
            entry = _Reservation(demand, local=False, running=False, tells_memory=tells_memory)
            if answer is not None:
                entry.card_id, entry.shared = answer.id, bool(answer.shared_memory)
            self._entries[key] = entry
            return CapacityGrant(entry.card_id)

    def try_reserve(self, key: tuple[str, ...], demand: JobDemand) -> bool:
        """Reserve all of ``demand`` of a job under ``key``, or nothing."""

        return isinstance(self.take(key, demand), CapacityGrant)

    def reserve(self, key: tuple[str, ...], demand: JobDemand, *, local: bool = False) -> None:
        """Count ``demand`` of running work, whether it fits or not; the same key is replaced.

        A job that was admitted under ``key`` keeps its card. When no card fits, the one with the
        most free memory counts the demand.
        """

        with self._lock:
            entry = _Reservation(demand, local, running=True)
            held = self._entries.get(key)
            if held is not None and held.card_id and held.demand == demand:
                entry = replace(held, local=local, running=True)
            elif demand.gpu_memory_bytes:
                items = self._others(key)
                card = self._fitting(items, demand) or max(
                    dedicated_first(
                        card for card in self._free_cards(items) or () if demand.accepts(card)
                    ),
                    key=lambda card: card.free_bytes or 0,
                    default=None,
                )
                if card is not None:
                    entry.card_id, entry.shared = card.id, bool(card.shared_memory)
            self._entries[key] = entry

    def loaded(
        self,
        key: tuple[str, ...],
        *,
        memory_bytes: int | None = None,
        gpu_memory_bytes: int | None = None,
    ) -> bool:
        """The work of ``key`` uses its memory now: a measurement that starts later shows it.

        ``None`` is all of the demand. The rest of a smaller value stays pending.
        """

        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                return False
            memory, graphics = entry.demand.memory_bytes, entry.demand.gpu_memory_bytes
            entry.told = (
                self._clock(),
                memory if memory_bytes is None else min(memory, memory_bytes),
                graphics if gpu_memory_bytes is None else min(graphics, gpu_memory_bytes),
            )
            return True

    def card_of(self, key: tuple[str, ...]) -> str | None:
        with self._lock:
            entry = self._entries.get(key)
            return None if entry is None else entry.card_id

    def free(self, key: tuple[str, ...]) -> bool:
        with self._lock:
            entry = self._entries.pop(key, None)
            if entry is not None and entry.card_id is not None:
                self.card_was_freed = True
            return entry is not None

    def withdraw(self, key: tuple[str, ...]) -> None:
        """Free a reservation whose work did not start; running work keeps it until it ends."""

        with self._lock:
            entry = self._entries.get(key)
            if entry is not None and not entry.running:
                del self._entries[key]

    def record_cards(
        self, reader: int, cards: tuple[GraphicsCard, ...], started: float | None = None
    ) -> None:
        """Take the cards of one reader; ``started`` is the time before the reader ran."""

        with self._lock:
            self._cards[reader] = cards
            started = self._clock() if started is None else started
            measured = {card.id for card in cards}
            shared = any(card.shared_memory for card in cards)
            for item in self._entries.values():
                if item.card_id in measured:
                    item.measured("card", started)
                if shared:
                    item.measured("shared", started)

    def record(self, sample: ResourceSample, started: float | None = None) -> None:
        """Take one measurement of the machine; ``started`` is the time before it."""

        with self._lock:
            self._sample = sample
            started = self._clock() if started is None else started
            for item in self._entries.values():
                item.measured("machine", started)
            used = sample.cpus_used
            if used is None or used / self._measured_cpus > self.capacity.calm_load:
                self._calm_since = None
            elif self._calm_since is None:
                self._calm_since = self._clock()

    def current(self) -> NodeResources:
        """The exact values, for the view of this node."""

        slots = self._slots_free()
        with self._lock:
            sample = self._sample
            items = self._others()
            reserved = self._reserved(items)
            cards = self._free_cards(items)
            calm: bool | None = None
            if sample.cpus_used is not None:
                calm = (
                    not any(item.local for item in self._entries.values())
                    and self._calm_since is not None
                    and self._clock() - self._calm_since >= self.capacity.calm_seconds
                    and sample.on_battery is not True
                    and sample.metered is not True
                )
            return NodeResources(
                slots_free=slots,
                cpus_total=self._cpus,
                cpus_free=self._free_cpus(reserved),
                memory_total_bytes=self._memory,
                memory_free_bytes=self._free_memory(items),
                gpu_slots_free=max(0, self.capacity.gpu_slots - reserved.gpu),
                disk_total_bytes=sample.disk_total_bytes,
                disk_free_bytes=sample.disk_free_bytes,
                disk_busy=sample.disk_busy,
                cpu_waiting=sample.cpu_waiting,
                memory_waiting=sample.memory_waiting,
                on_battery=sample.on_battery,
                metered=sample.metered,
                calm=calm,
                cards=None if cards is None else cards[:MAX_CARDS],
            )

    def published(self) -> NodeResources:
        """The values for the member record: a measured value moves only by a full step."""

        current = self.current()
        steps = {
            "cpus_free": 0.05 * self._cpus,
            "memory_free_bytes": 0.05 * self._memory,
            "disk_free_bytes": _GIB,
            "disk_busy": 0.05,
            "cpu_waiting": 5.0,
            "memory_waiting": 5.0,
        }
        with self._lock:
            last = self._published
            if last is not None:
                kept = {
                    name: getattr(last, name)
                    for name, step in steps.items()
                    if getattr(last, name) is not None
                    and getattr(current, name) is not None
                    and abs(getattr(current, name) - getattr(last, name)) < step - 1e-9
                }
                current = replace(current, cards=_kept_cards(last, current), **kept)
            self._published = current
            return current


class CapacityMonitor:
    """Once for each heartbeat: samples the machine, calls the ``advertise`` functions, and
    announces the values that changed. The cards are read at their own, longer interval.

    A node without a network measures too, with ``announce=False``."""

    def __init__(
        self, runtime: "NetworkRuntime", ledger: CapacityLedger | None, *, announce: bool = True
    ) -> None:
        self.runtime = runtime
        self.ledger = ledger
        self.announce = announce
        self._reading = threading.Lock()  # one measurement at a time
        self._measured = False
        self._cards_due = 0.0
        self._cards_wanted = True
        self._loop: asyncio.AbstractEventLoop | None = None
        self._wake = asyncio.Event()
        previous: list[tuple[float, float]] = []
        disk = DiskActivity()
        self._sample: Callable[[], ResourceSample] = (
            ledger is not None and ledger.capacity.sample
        ) or (lambda: read_machine(previous, runtime.key_dir, disk=disk))
        # What failed at its last call: one message is enough until it works again.
        self._failed: set[str] = set()
        self._published: NodeResources | None = None
        self._advertised: dict[str, Any] = {}

    def _read_sample(self) -> ResourceSample:
        sample = self._sample()
        if not isinstance(sample, ResourceSample):
            raise TypeError(f"capacity.sample must return a ResourceSample, not {sample!r}")
        return sample

    def _call(self, name: str, function: Callable[[], Any]) -> tuple[bool, Any]:
        try:
            value = function()
        except Exception:
            if name not in self._failed:
                logger.exception("%s failed", name)
            self._failed.add(name)
            return False, None
        self._failed.discard(name)
        return True, value

    def _read(self, ledger: CapacityLedger) -> None:
        started = ledger.now()
        succeeded, sample = self._call("capacity sample", self._read_sample)
        if succeeded:
            ledger.record(sample, started)
        if self._cards_wanted or started >= self._cards_due:
            self._cards_wanted = False
            self._cards_due = started + ledger.capacity.card_interval_seconds
            ledger.card_was_freed = False  # a reservation that ends from now on sets it again
            for index, reader in enumerate(ledger.card_readers):
                started = ledger.now()
                name = f"card reader {getattr(reader, '__name__', index)!r}"
                succeeded, cards = self._call(name, partial(_cards_of, reader))
                if succeeded:
                    ledger.record_cards(index, cards, started)
        self._measured = True

    def ensure_measured(self) -> None:
        """Measure now when nothing is measured yet: a first reservation must see other programs."""

        if self.ledger is None or self._measured:
            return
        with self._reading:
            if not self._measured:
                self._read(self.ledger)

    def measure_again(self) -> bool:
        """Read the cards now when a reservation on a card ended after the last reading."""

        if self.ledger is None or not self.ledger.card_was_freed:
            return False
        with self._reading:
            self._cards_wanted = True
            self._read(self.ledger)
        return True

    def refresh(self) -> None:
        """Read the machine and the cards soon, not at their next time. Any thread."""

        self._cards_wanted = True
        if self._loop is not None:
            try:
                self._loop.call_soon_threadsafe(self._wake.set)
            except RuntimeError:
                return  # the loop closed: the node stops

    def _measure(self) -> dict[str, Any]:
        """Runs in a worker thread; a function that raises keeps its last value."""

        if self.ledger is not None:
            with self._reading:
                self._read(self.ledger)
        values: dict[str, Any] = {}
        if not self.announce:
            return values
        for key, function in self.runtime.config.advertise.items():
            # A copy: the application can change the object that its function returned.
            succeeded, value = self._call(
                f"advertise function {key!r}", partial(_copy_of, function)
            )
            if succeeded:
                values[key] = value
        return values

    async def sample_once(self) -> None:
        for key, value in (await asyncio.to_thread(self._measure)).items():
            if key in self._advertised and self._advertised[key] == value:
                continue
            self._advertised[key] = value
            try:
                self.runtime.peers.set_advertised(key, value)
            except (NetworkError, ValueError):
                logger.exception("advertising %r failed", key)
        if self.ledger is None or not self.announce:
            return
        published = self.ledger.published()
        if published != self._published:
            self._published = published
            self.runtime.peers.resources_changed()
            self.runtime.admission_changed()

    async def run(self) -> None:
        self._loop = asyncio.get_running_loop()
        while True:
            self._wake.clear()
            await self.sample_once()
            try:
                async with asyncio.timeout(self.runtime.config.heartbeat_interval_seconds):
                    await self._wake.wait()
            except TimeoutError:
                continue
            await asyncio.sleep(REFRESH_DELAY_SECONDS)


__all__ = ["CapacityGrant", "CapacityLedger", "CapacityMonitor", "read_machine"]
