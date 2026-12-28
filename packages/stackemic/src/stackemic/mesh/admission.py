"""Job offers, admission, and the label and requirement rules for routed jobs."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal, Mapping, Protocol

from .errors import NetworkConfigError
from .resources import JobDemand

if TYPE_CHECKING:
    from .routing import RoutingStrategy  # ``routing`` imports this module

ReleaseOutcome = Literal["not_claimed", "succeeded", "failed", "cancelled", "lost"]

LABEL_PATTERN = re.compile(r"^[a-z0-9][a-z0-9._-]{0,62}$")
MAX_LABELS = 32
MAX_REQUIREMENTS_BYTES = 16 * 1024
# SQLite reads the labels of a queued job, and it refuses JSON nested deeper than 1000 levels.
MAX_REQUIREMENTS_DEPTH = 32
# The largest lead or delay that a priority gives a job in the offer order: one day. The limit
# keeps a job from waiting without end behind newer jobs with a higher priority.
MAX_PRIORITY_SECONDS = 86_400.0


@dataclass(frozen=True)
class JobOffer:
    """A queued routed job that a runner may admit before it claims the job."""

    origin_node: str
    dispatch_id: str
    operation: str
    queue: str
    requirements: Mapping[str, Any]
    created_at: float
    priority_seconds: float = 0.0
    revision: int = 0


class JobAdmission(Protocol):
    """Decides whether a runner takes a job, and learns how each admitted job ended."""

    def admit(self, offer: JobOffer) -> bool: ...

    def release(self, offer: JobOffer, outcome: ReleaseOutcome) -> None: ...


@dataclass(frozen=True)
class JobPolicy:
    """How a runner treats the jobs of one application."""

    admission: JobAdmission | None = None
    routing: RoutingStrategy | None = None

    def over(self, parent: JobPolicy) -> JobPolicy:
        """This policy, with each value that it leaves open taken from ``parent``."""

        return JobPolicy(
            admission=parent.admission if self.admission is None else self.admission,
            routing=parent.routing if self.routing is None else self.routing,
        )


def validate_labels(value: Any, label: str) -> tuple[str, ...]:
    if not isinstance(value, (list, tuple)) or len(value) > MAX_LABELS:
        raise NetworkConfigError(f"{label} must be a list of at most {MAX_LABELS} labels")
    for item in value:
        if not isinstance(item, str) or not LABEL_PATTERN.fullmatch(item):
            raise NetworkConfigError(f"{label} contains an invalid label: {item!r}")
    return tuple(sorted(set(value)))


def _check_json_shape(requirements: Mapping[str, Any]) -> None:
    """Refuse values that SQLite cannot read as JSON: deep nesting, infinity, and NaN."""

    containers: list[Any] = [requirements]
    for _ in range(MAX_REQUIREMENTS_DEPTH):
        items = [
            item
            for container in containers
            for item in (container.values() if isinstance(container, Mapping) else container)
        ]
        if any(isinstance(item, float) and not math.isfinite(item) for item in items):
            raise ValueError("job requirements must hold finite numbers")
        containers = [item for item in items if isinstance(item, (Mapping, list, tuple))]
        if not containers:
            return
    raise ValueError(f"job requirements must be nested at most {MAX_REQUIREMENTS_DEPTH} levels")


def validate_requirements(value: Any) -> dict[str, Any]:
    # Imported here: ``certificates`` imports ``config``, which imports this module.
    from .certificates import canonical_bytes

    if not isinstance(value, Mapping):
        raise ValueError("job requirements must be a mapping")
    requirements = dict(value)
    if "labels" in requirements:
        try:
            requirements["labels"] = list(
                validate_labels(requirements["labels"], "requirements.labels")
            )
        except NetworkConfigError as error:
            raise ValueError(str(error)) from error
    _check_json_shape(requirements)
    try:
        size = len(canonical_bytes(requirements))
    except (TypeError, ValueError) as error:
        raise ValueError("job requirements must be JSON values") from error
    if size > MAX_REQUIREMENTS_BYTES:
        raise ValueError(f"job requirements must be at most {MAX_REQUIREMENTS_BYTES} bytes")
    JobDemand.of(requirements)  # checks the demand keys; their values stay as given
    return requirements


def validate_priority(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("priority_seconds must be a number")
    if not abs(value) <= MAX_PRIORITY_SECONDS:  # also refuses NaN
        raise ValueError(
            f"priority_seconds must be from -{MAX_PRIORITY_SECONDS:g} to {MAX_PRIORITY_SECONDS:g}"
        )
    return float(value)


def is_job_admission(value: Any) -> bool:
    return callable(getattr(value, "admit", None)) and callable(getattr(value, "release", None))


__all__ = [
    "JobAdmission",
    "JobOffer",
    "LABEL_PATTERN",
    "MAX_LABELS",
    "MAX_PRIORITY_SECONDS",
    "MAX_REQUIREMENTS_BYTES",
    "MAX_REQUIREMENTS_DEPTH",
    "ReleaseOutcome",
    "is_job_admission",
    "validate_labels",
    "validate_priority",
    "validate_requirements",
]
