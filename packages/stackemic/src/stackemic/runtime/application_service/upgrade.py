"""Candidate-side runtime upgrade fencing."""

from __future__ import annotations

import math
import time
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Iterator

from .control import ApplicationRuntimeControlError, _stop_application_runtime_coordinated
from .coordination import runtime_lifecycle_lock
from .maintenance import MaintenanceLease, acquire_maintenance_lease


@dataclass(frozen=True)
class CandidateRuntimeUpgrade:
    maintenance_lease: MaintenanceLease
    stop_receipt: dict[str, Any]


@contextmanager
def candidate_runtime_upgrade(
    app_name: str,
    *,
    timeout_seconds: float,
) -> Iterator[CandidateRuntimeUpgrade]:
    """Fence startup and safely stop an older supported runtime generation."""

    if not math.isfinite(timeout_seconds) or timeout_seconds <= 0:
        raise ApplicationRuntimeControlError(
            "candidate_runtime_upgrade_timeout_invalid",
            "Candidate runtime upgrade timeout must be finite and positive.",
        )
    deadline = time.monotonic() + timeout_seconds
    with runtime_lifecycle_lock(app_name, timeout_seconds=timeout_seconds):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise ApplicationRuntimeControlError(
                "candidate_runtime_upgrade_timeout",
                "Candidate runtime upgrade reached its deadline before maintenance admission.",
            )
        lease = acquire_maintenance_lease(app_name, timeout_seconds=remaining)
        try:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ApplicationRuntimeControlError(
                    "candidate_runtime_upgrade_timeout",
                    "Candidate runtime upgrade reached its deadline before runtime stop.",
                )
            receipt = _stop_application_runtime_coordinated(
                app_name,
                timeout_seconds=remaining,
            )
            yield CandidateRuntimeUpgrade(maintenance_lease=lease, stop_receipt=receipt)
        finally:
            lease.release()


__all__ = ["CandidateRuntimeUpgrade", "candidate_runtime_upgrade"]
