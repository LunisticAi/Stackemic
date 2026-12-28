from __future__ import annotations

from dataclasses import dataclass, replace
from hashlib import sha256
from typing import Any, Literal, Mapping
from urllib.parse import quote, unquote

JobOutcome = Literal["succeeded", "cancelled", "failed"]
JobState = Literal["pending", "running", "retry", "succeeded", "cancelled", "failed"]


@dataclass(frozen=True)
class JobCheckpointReceipt:
    id: str
    job_id: str
    sequence: int
    key: str
    payload: Mapping[str, Any]
    attempt: int
    created_at: float
    kind: Literal["checkpoint", "terminal"] = "checkpoint"
    outcome: JobOutcome | None = None
    apply: bool = True

    def duplicate(self) -> "JobCheckpointReceipt":
        return replace(self, apply=False)


@dataclass(frozen=True)
class JobHandle:
    id: str
    operation: str
    idempotency_key: str
    state: JobState
    node_id: str | None
    origin_node: str | None


@dataclass(frozen=True)
class JobStatus:
    id: str
    operation: str
    idempotency_key: str
    state: JobState
    attempt: int
    max_attempts: int
    checkpoint_sequence: int
    checkpoint_id: str | None
    checkpointed_at: float | None
    lease_expires_at: float | None
    cancel_requested_at: float | None
    cancel_reason: str | None
    request_id: str | None
    created_at: float
    updated_at: float
    started_at: float | None
    completed_at: float | None
    last_error_type: str | None
    last_error_message: str | None
    node_id: str | None
    result: Mapping[str, Any] | None
    origin_node: str | None


@dataclass(frozen=True)
class JobMove:
    """The answer of ``jobs.move()``: whether the queued job moved, and its status after the call."""

    moved: bool
    status: JobStatus


@dataclass(frozen=True)
class ClaimedJob:
    id: str
    operation: str
    payload: Mapping[str, Any]
    idempotency_key: str
    attempt: int
    max_attempts: int
    request_id: str | None
    worker_id: str
    lease_token: str
    lease_expires_at: float
    checkpoint_sequence: int
    resume_checkpoint: JobCheckpointReceipt | None
    origin_node: str | None
    dispatch_id: str | None
    dispatch_generation: int | None
    requirements: Mapping[str, Any]


@dataclass(frozen=True)
class CheckpointPlan:
    receipt: JobCheckpointReceipt
    encoded_payload: str
    payload_fingerprint: str
    apply: bool
    error: Mapping[str, Any] | None = None


class JobIdempotencyConflict(ValueError):
    """An enqueue idempotency key was reused for different work."""


class JobCancellationRequested(Exception):
    """The durable job has a committed cancellation request."""

    def __init__(self, reason: str | None = None) -> None:
        self.reason = reason
        super().__init__(reason or "Durable job cancellation was requested.")


class JobLeaseLost(RuntimeError):
    """The attempt fence or unexpired lease no longer authorizes writes."""


class JobCheckpointConflict(ValueError):
    """A checkpoint key was reused with different immutable state."""


class JobProtocolError(RuntimeError):
    """A job handler violated the checkpoint/terminal execution protocol."""


def namespaced_job_key(ownership: Any, key: str) -> str:
    def fingerprint(value: Any) -> str:
        return sha256(str(value or "-").encode()).hexdigest()[:12]

    encoded = "|".join(
        (
            "v1",
            fingerprint(ownership.project_key),
            quote(str(ownership.application_id), safe=""),
            fingerprint(ownership.endpoint_id),
            fingerprint(ownership.tenant_id),
            fingerprint(ownership.workspace_id),
            fingerprint(ownership.principal_id),
            quote(str(key), safe=""),
        )
    )
    if len(encoded) > 255:
        raise ValueError("Namespaced idempotency_key must be at most 255 characters")
    return encoded


def child_job_key(parent_key: str, key: str) -> str:
    """Store the key of a child job in the ownership namespace of its parent job."""

    raw = str(parent_key)
    if not (raw.startswith("v1|") and raw.count("|") in {6, 7}):
        return str(key)
    encoded = f"{raw.rsplit('|', 1)[0]}|{quote(str(key), safe='')}"
    if len(encoded) > 255:
        raise ValueError("Namespaced idempotency_key must be at most 255 characters")
    return encoded


def public_job_key(key: str) -> str:
    raw = str(key)
    if raw.startswith("v1|") and raw.count("|") in {6, 7}:
        return unquote(raw.rsplit("|", 1)[1])
    return raw


__all__ = [
    "CheckpointPlan",
    "ClaimedJob",
    "JobCancellationRequested",
    "JobCheckpointConflict",
    "JobCheckpointReceipt",
    "JobHandle",
    "JobIdempotencyConflict",
    "JobLeaseLost",
    "JobMove",
    "JobOutcome",
    "JobProtocolError",
    "JobState",
    "JobStatus",
    "child_job_key",
    "namespaced_job_key",
    "public_job_key",
]
