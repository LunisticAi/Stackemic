"""Startup phases that a starting runtime publishes for its launchers and operators.

The runtime that owns the service lock records each phase in the private runtime
directory and writes one line to the service log. A launcher that times out reads
the record of the current lock owner, so it can tell a runtime that is still
starting from a runtime that is ready but does not answer.
"""

from __future__ import annotations

import json
import math
import os
import sys
import time
from pathlib import Path
from typing import Any

from stackemic.security.files import read_private_file

from .coordination import _atomic_write_json
from .paths import startup_progress_file

STARTUP_PHASES: tuple[str, ...] = (
    "lock_acquired",
    "app_import_started",
    "app_import_finished",
    "lifespan_started",
    "ready",
)

_SOURCE = "stackemic-application-runtime"
_FIELDS = frozenset({"source", "app_name", "startup_attempt_id", "pid", "phase", "recorded_at"})
_MAX_BYTES = 4096


def record_startup_phase(
    home: Path,
    *,
    app_name: str,
    startup_attempt_id: str,
    phase: str,
) -> None:
    """Record that this process reached ``phase`` and log the phase to the service log."""

    if phase not in STARTUP_PHASES:
        raise ValueError(f"Unknown application runtime startup phase {phase!r}.")
    recorded_at = time.time()
    _atomic_write_json(
        startup_progress_file(home),
        {
            "source": _SOURCE,
            "app_name": app_name,
            "startup_attempt_id": startup_attempt_id,
            "pid": os.getpid(),
            "phase": phase,
            "recorded_at": recorded_at,
        },
    )
    print(
        f"{time.strftime('%Y-%m-%dT%H:%M:%S', time.localtime(recorded_at))} "
        f"stackemic runtime startup: phase={phase} app={app_name} pid={os.getpid()} "
        f"startup_attempt={startup_attempt_id}",
        file=sys.stderr,
        flush=True,
    )


def read_startup_progress(home: Path, *, app_name: str, pid: int | None) -> dict[str, Any] | None:
    """Return the startup record of process ``pid``, or ``None`` when it published none."""

    if pid is None:
        return None
    try:
        payload = json.loads(
            read_private_file(
                startup_progress_file(home),
                max_bytes=_MAX_BYTES,
                subject="application runtime startup progress",
            )
        )
    except (OSError, RuntimeError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict) or set(payload) != _FIELDS:
        return None
    recorded_at = payload["recorded_at"]
    if (
        payload["source"] != _SOURCE
        or payload["app_name"] != app_name
        or payload["pid"] != pid
        or payload["phase"] not in STARTUP_PHASES
        or not isinstance(payload["startup_attempt_id"], str)
        or isinstance(recorded_at, bool)
        or not isinstance(recorded_at, (int, float))
        or not math.isfinite(float(recorded_at))
    ):
        return None
    return payload


__all__ = ["STARTUP_PHASES", "read_startup_progress", "record_startup_phase"]
