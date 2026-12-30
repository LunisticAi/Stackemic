"""What a node offers to jobs, what it has free, and what a job asks for. Data only, no I/O."""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass, fields
from typing import Any, Callable, Iterable, Literal, Mapping

from .errors import NetworkConfigError

# Every number that another node sends or a job declares stays within these limits.
MAX_CPUS = 4096.0
MAX_BYTES = 2**50
MAX_SLOTS = 1024
MAX_WAITING = 100.0
MAX_CARDS = 16
MAX_CARD_TEXT = 64


def _number(value: Any, limit: float) -> float | None:
    """``value`` as a float from 0 to ``limit``, or ``None``."""

    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if not 0 <= value <= limit:  # also refuses NaN and infinity
        return None
    return float(value)


def _integer(value: Any, limit: int) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= limit:
        return None
    return value


def _text(value: Any) -> str | None:
    if not isinstance(value, str) or not 0 < len(value) <= MAX_CARD_TEXT:
        return None
    return value if value.isprintable() else None


def _read(name: str, value: Any) -> Any:
    """``value`` as the resource field ``name``, or ``None`` when it is not valid for it."""

    if name == "cards":
        return _read_cards(value)

    if name in ("on_battery", "metered", "calm"):
        return value if isinstance(value, bool) else None
    if name in ("slots_free", "gpu_slots_free"):
        return _integer(value, MAX_SLOTS)
    if name.endswith("_bytes"):
        return _integer(value, MAX_BYTES)
    if name == "disk_busy":
        return _number(value, 1.0)
    return _number(value, MAX_WAITING if name.endswith("_waiting") else MAX_CPUS)


@dataclass(frozen=True)
class GraphicsCard:
    """One graphics card. ``None`` means that the value is not known."""

    id: str  # stable on its node: the UUID of an NVIDIA card, or the PCI address
    name: str | None = None
    vendor: str | None = None
    total_bytes: int | None = None
    free_bytes: int | None = None
    #: The card uses the memory of the machine: its free memory and that of the machine are the
    #: same bytes and are never added.
    shared_memory: bool | None = False

    def __post_init__(self) -> None:
        for name in ("id", "name", "vendor"):
            value = getattr(self, name)
            if (value is not None or name == "id") and _text(value) is None:
                raise ValueError(f"GraphicsCard.{name} is invalid: {value!r}")
        for name in ("total_bytes", "free_bytes"):
            value = getattr(self, name)
            if value is not None and _integer(value, MAX_BYTES) is None:
                raise ValueError(f"GraphicsCard.{name} is invalid: {value!r}")
        if self.shared_memory is not None and not isinstance(self.shared_memory, bool):
            raise ValueError(f"GraphicsCard.shared_memory is invalid: {self.shared_memory!r}")


#: Reads the cards of one source: ``()`` when the machine has none. It raises when it cannot tell.
CardReader = Callable[[], Iterable[GraphicsCard]]


def _read_cards(value: Any) -> tuple[GraphicsCard, ...] | None:
    """The cards that another node sent; a bad field is unknown, and a card without ID is left out."""

    if not isinstance(value, (list, tuple)) or len(value) > MAX_CARDS:
        return None
    cards: dict[str, GraphicsCard] = {}
    for item in value:
        card_id = _text(item.get("id")) if isinstance(item, Mapping) else None
        if card_id is None or card_id in cards:
            continue
        total = _integer(item.get("total_bytes"), MAX_BYTES)
        free = _integer(item.get("free_bytes"), MAX_BYTES)
        shared = item.get("shared_memory")
        cards[card_id] = GraphicsCard(
            id=card_id,
            name=_text(item.get("name")),
            vendor=_text(item.get("vendor")),
            total_bytes=total,
            free_bytes=free if free is None or total is None else min(free, total),
            shared_memory=shared if isinstance(shared, bool) else None,
        )
    return tuple(cards.values())


@dataclass(frozen=True)
class NodeCapacity:
    """The part of this machine that jobs may use, and when the node counts as calm."""

    max_cpus: float | None = None  # None: every CPU of the machine
    max_memory_bytes: int | None = None  # None: all memory of the machine
    gpu_slots: int = 0
    calm_load: float = 0.25  # the largest CPU share of a calm node
    calm_seconds: float = 60.0
    sample: Callable[[], ResourceSample] | None = None  # replaces the machine reader
    #: The part of each card that reservations may use: one value for every card, or a value by
    #: card ID. ``None``, or a card that is not named: the whole card.
    max_gpu_memory_bytes: int | Mapping[str, int] | None = None
    #: ``None``: the readers of Stackemic, for the cards of every vendor.
    card_readers: tuple[CardReader, ...] | None = None
    card_interval_seconds: float = 10.0  # how often the cards are read

    def __post_init__(self) -> None:
        def require(valid: bool, name: str) -> None:
            if not valid:
                raise NetworkConfigError(f"capacity.{name} is invalid: {getattr(self, name)!r}")

        require(self.max_cpus is None or bool(_number(self.max_cpus, MAX_CPUS)), "max_cpus")
        require(
            self.max_memory_bytes is None or bool(_integer(self.max_memory_bytes, MAX_BYTES)),
            "max_memory_bytes",
        )
        require(_integer(self.gpu_slots, MAX_SLOTS) is not None, "gpu_slots")
        require(_number(self.calm_load, 1.0) is not None, "calm_load")
        require(_number(self.calm_seconds, math.inf) is not None, "calm_seconds")
        require(self.sample is None or callable(self.sample), "sample")
        limits = self.max_gpu_memory_bytes
        if isinstance(limits, Mapping):
            valid = all(_text(key) and _integer(item, MAX_BYTES) for key, item in limits.items())
            object.__setattr__(self, "max_gpu_memory_bytes", dict(limits))
        else:
            valid = limits is None or bool(_integer(limits, MAX_BYTES))
        require(valid, "max_gpu_memory_bytes")
        readers = self.card_readers
        require(
            readers is None
            or (isinstance(readers, (list, tuple)) and all(callable(item) for item in readers)),
            "card_readers",
        )
        if readers is not None:
            object.__setattr__(self, "card_readers", tuple(readers))
        require(bool(_number(self.card_interval_seconds, math.inf)), "card_interval_seconds")

    def card_limit(self, card: GraphicsCard) -> int | None:
        """The bytes of ``card`` that reservations may use, or ``None`` when nobody knows it."""

        limits = self.max_gpu_memory_bytes
        limit = limits.get(card.id) if isinstance(limits, Mapping) else limits
        known = [value for value in (limit, card.total_bytes) if value is not None]
        return min(known) if known else None


@dataclass(frozen=True)
class ResourceSample:
    """One measurement of this machine. ``None`` means that the value is not known."""

    cpus_used: float | None = None
    memory_free_bytes: int | None = None
    disk_total_bytes: int | None = None
    disk_free_bytes: int | None = None
    #: The share of the time since the last reading in which the busiest physical disk had work.
    disk_busy: float | None = None
    cpu_waiting: float | None = None  # /proc/pressure "some avg10", in percent
    memory_waiting: float | None = None
    on_battery: bool | None = None
    metered: bool | None = None

    def __post_init__(self) -> None:
        for item in fields(self):
            value = getattr(self, item.name)
            if value is not None and _read(item.name, value) is None:
                raise ValueError(f"ResourceSample.{item.name} is invalid: {value!r}")


@dataclass(frozen=True)
class NodeResources:
    """The resources of one node as ``NodeView.resources``; every field is ``None`` when unknown."""

    slots_free: int | None = None
    cpus_total: float | None = None
    cpus_free: float | None = None
    memory_total_bytes: int | None = None
    memory_free_bytes: int | None = None
    gpu_slots_free: int | None = None
    disk_total_bytes: int | None = None  # of the volume with the key directory, as the free bytes
    disk_free_bytes: int | None = None
    disk_busy: float | None = None  # 0.0 to 1.0, of the busiest physical disk
    cpu_waiting: float | None = None
    memory_waiting: float | None = None
    on_battery: bool | None = None
    metered: bool | None = None
    calm: bool | None = None
    #: ``()`` when the node has no card, and ``None`` when it does not know or does not tell.
    cards: tuple[GraphicsCard, ...] | None = None

    def to_wire(self) -> dict[str, Any]:
        wire = {name: value for name, value in asdict(self).items() if value is not None}
        if self.cards is not None:
            wire["cards"] = [
                {name: value for name, value in asdict(card).items() if value is not None}
                for card in self.cards
            ]
        return wire

    def fitting_cards(self, demand: JobDemand) -> tuple[GraphicsCard, ...]:
        """The cards of the wanted vendor that have room for ``demand``, each one alone."""

        needed = demand.gpu_memory_bytes
        machine = self.memory_free_bytes
        return tuple(
            card
            for card in self.cards or ()
            if demand.accepts(card)
            and card.free_bytes is not None
            and card.free_bytes >= needed
            # On a shared card, both amounts come from the memory of the machine.
            and (
                not card.shared_memory or machine is None or machine >= needed + demand.memory_bytes
            )
        )

    @classmethod
    def from_wire(cls, value: Any) -> NodeResources:
        """Read the value of another node; a bad field is unknown and never raises."""

        if not isinstance(value, Mapping):
            return cls()
        read = {item.name: _read(item.name, value.get(item.name)) for item in fields(cls)}
        for free, total in (
            ("cpus_free", "cpus_total"),
            ("memory_free_bytes", "memory_total_bytes"),
            ("disk_free_bytes", "disk_total_bytes"),
        ):
            if read[free] is not None and read[total] is not None:
                read[free] = min(read[free], read[total])
        return cls(**read)


@dataclass(frozen=True)
class JobDemand:
    """The capacity that one job reserves; each field is a requirement key of the same name."""

    cpus: float = 0.0
    memory_bytes: int = 0
    gpu: int = 0
    gpu_memory_bytes: int = 0  # on one card
    gpu_vendor: str | None = None  # of that card, for example "nvidia"; ``None``: any vendor

    def accepts(self, card: GraphicsCard) -> bool:
        """Whether ``card`` has the wanted vendor."""

        return self.gpu_vendor is None or (card.vendor or "").lower() == self.gpu_vendor

    @classmethod
    def of(cls, requirements: Mapping[str, Any]) -> JobDemand:
        """Read the demand of ``requirements``; raise ``ValueError`` for an invalid value.

        ``gpu: True`` is one GPU slot.
        """

        cpus = _number(requirements.get("cpus", 0), MAX_CPUS)
        if cpus is None:
            raise ValueError(f"requirements.cpus must be a number from 0 to {MAX_CPUS:g}")
        memory = _integer(requirements.get("memory_bytes", 0), MAX_BYTES)
        if memory is None:
            raise ValueError(f"requirements.memory_bytes must be an integer from 0 to {MAX_BYTES}")
        raw = requirements.get("gpu", 0)
        gpu = _integer(int(raw) if isinstance(raw, bool) else raw, MAX_SLOTS)
        if gpu is None:
            raise ValueError(f"requirements.gpu must be a boolean or from 0 to {MAX_SLOTS} slots")
        gpu_memory = _integer(requirements.get("gpu_memory_bytes", 0), MAX_BYTES)
        if gpu_memory is None:
            raise ValueError(
                f"requirements.gpu_memory_bytes must be an integer from 0 to {MAX_BYTES}"
            )
        if gpu_memory and gpu > 1:
            raise ValueError(
                "requirements.gpu_memory_bytes is the memory of one card, so gpu must be 0 or 1"
            )
        vendor = requirements.get("gpu_vendor")
        if vendor is not None:
            if _text(vendor) is None:
                raise ValueError('requirements.gpu_vendor must be a vendor, for example "nvidia"')
            if not gpu_memory:
                raise ValueError("requirements.gpu_vendor needs requirements.gpu_memory_bytes")
            vendor = vendor.lower()
        return cls(
            cpus=cpus,
            memory_bytes=memory,
            gpu=gpu,
            gpu_memory_bytes=gpu_memory,
            gpu_vendor=vendor,
        )


def dedicated_first(cards: Iterable[GraphicsCard]) -> tuple[GraphicsCard, ...]:
    """The cards with their own memory, or all of ``cards`` when none has it."""

    cards = tuple(cards)
    return tuple(card for card in cards if not card.shared_memory) or cards


#: The requirement keys that say how much of a node a job uses.
DEMAND_KEYS = frozenset(item.name for item in fields(JobDemand))


@dataclass(frozen=True)
class CapacityRefusal:
    """Why ``capacity.try_reserve`` reserved nothing. It is false in a condition."""

    reason: str
    #: The most graphics memory that one card can give now; ``None`` when no card has a known value.
    largest_free_gpu_memory_bytes: int | None = None

    def __bool__(self) -> Literal[False]:
        return False


__all__ = [
    "DEMAND_KEYS",
    "CapacityRefusal",
    "CardReader",
    "GraphicsCard",
    "JobDemand",
    "NodeCapacity",
    "NodeResources",
    "ResourceSample",
    "dedicated_first",
]
