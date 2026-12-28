"""The generation record of an installed application runtime.

Each runtime generation records itself in the private ``generation.json`` file of
its runtime home: ``running`` before it serves, ``stopping`` from its first stop
request, and ``stopped`` on every exit that is not a crash. The record names the
runtime process, so a client can tell a runtime that is stopping from one whose
endpoint does not answer, and can stop that exact process.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, get_args

from stackemic.runtime.serve.lifecycle import STOP_REASONS, StopReason
from stackemic.security.files import read_private_file

from .coordination import _atomic_write_json

GenerationState = Literal["running", "stopping", "stopped"]
GENERATION_STATES: frozenset[str] = frozenset(get_args(GenerationState))

_SOURCE = "stackemic-application-runtime"
_FIELDS = frozenset(
    {
        "source",
        "runtime_id",
        "state",
        "stop_reason",
        "pid",
        "process_started_at",
        "cancelled_requests",
        "forced",
    }
)
_MAX_BYTES = 4096


@dataclass(frozen=True)
class GenerationRecord:
    """How one runtime generation runs or ended.

    ``cancelled_requests`` counts the requests that the stop ended before they
    returned. ``forced`` is true when a second stop ended the generation without
    waiting for its graceful shutdown.
    """

    runtime_id: str
    state: GenerationState
    pid: int
    process_started_at: float
    stop_reason: StopReason | None = None
    cancelled_requests: int = 0
    forced: bool = False

    def as_payload(self) -> dict[str, Any]:
        return {
            "source": _SOURCE,
            "runtime_id": self.runtime_id,
            "state": self.state,
            "stop_reason": self.stop_reason,
            "pid": self.pid,
            "process_started_at": self.process_started_at,
            "cancelled_requests": self.cancelled_requests,
            "forced": self.forced,
        }


def write_generation_record(path: Path, record: GenerationRecord) -> None:
    _atomic_write_json(path, record.as_payload())


def read_generation_record(path: Path) -> GenerationRecord | None:
    """Return the recorded generation, or ``None`` when it is missing or invalid."""

    try:
        path.lstat()
    except FileNotFoundError:
        return None
    try:
        payload = json.loads(
            read_private_file(
                path,
                max_bytes=_MAX_BYTES,
                subject="application runtime generation record",
            ).decode("utf-8")
        )
    except (OSError, RuntimeError, ValueError):
        return None
    if not isinstance(payload, dict) or set(payload) != _FIELDS:
        return None
    runtime_id = payload["runtime_id"]
    state = payload["state"]
    stop_reason = payload["stop_reason"]
    pid = payload["pid"]
    started_at = payload["process_started_at"]
    cancelled = payload["cancelled_requests"]
    forced = payload["forced"]
    if (
        payload["source"] != _SOURCE
        or not isinstance(runtime_id, str)
        or not runtime_id
        or state not in GENERATION_STATES
        or (stop_reason is not None and stop_reason not in STOP_REASONS)
        or not _positive_int(pid)
        or not _positive_number(started_at)
        or not _count(cancelled)
        or not isinstance(forced, bool)
    ):
        return None
    return GenerationRecord(
        runtime_id=runtime_id,
        state=state,
        pid=pid,
        process_started_at=float(started_at),
        stop_reason=stop_reason,
        cancelled_requests=cancelled,
        forced=forced,
    )


def _positive_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _count(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _positive_number(value: Any) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
        and value > 0
    )


__all__ = [
    "GENERATION_STATES",
    "GenerationRecord",
    "GenerationState",
    "read_generation_record",
    "write_generation_record",
]
