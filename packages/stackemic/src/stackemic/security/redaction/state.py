"""Shared redaction state and process-secret registry."""

from __future__ import annotations

import threading
from contextvars import ContextVar
from typing import Any

_ACTIVE_LOG_SECRETS: ContextVar[tuple[str, ...]] = ContextVar(
    "stackemic_active_log_secrets",
    default=(),
)
_ACTIVE_STDOUT_TARGET: ContextVar[Any | None] = ContextVar(
    "stackemic_active_stdout_target",
    default=None,
)
_ACTIVE_STDERR_TARGET: ContextVar[Any | None] = ContextVar(
    "stackemic_active_stderr_target",
    default=None,
)
_ACTIVE_STDOUT_REDACTOR: ContextVar[Any | None] = ContextVar(
    "stackemic_active_stdout_redactor",
    default=None,
)
_ACTIVE_STDERR_REDACTOR: ContextVar[Any | None] = ContextVar(
    "stackemic_active_stderr_redactor",
    default=None,
)
_ACTIVE_PROCESS_SECRET_LOCK = threading.RLock()
_ACTIVE_PROCESS_SECRET_COUNTS: dict[str, int] = {}
_ACTIVE_PROCESS_SECRET_GENERATION = 0


def _active_process_secrets_unlocked() -> tuple[str, ...]:
    return tuple(
        sorted(
            _ACTIVE_PROCESS_SECRET_COUNTS,
            key=lambda item: (-len(item), item),
        )
    )


def _active_process_secrets() -> tuple[str, ...]:
    with _ACTIVE_PROCESS_SECRET_LOCK:
        return _active_process_secrets_unlocked()


def _register_active_process_secrets(secrets: tuple[str, ...]) -> None:
    global _ACTIVE_PROCESS_SECRET_GENERATION
    with _ACTIVE_PROCESS_SECRET_LOCK:
        for secret in secrets:
            _ACTIVE_PROCESS_SECRET_COUNTS[secret] = _ACTIVE_PROCESS_SECRET_COUNTS.get(secret, 0) + 1
        _ACTIVE_PROCESS_SECRET_GENERATION += 1


def _unregister_active_process_secrets(secrets: tuple[str, ...]) -> None:
    global _ACTIVE_PROCESS_SECRET_GENERATION
    with _ACTIVE_PROCESS_SECRET_LOCK:
        for secret in secrets:
            count = _ACTIVE_PROCESS_SECRET_COUNTS.get(secret, 0)
            if count <= 1:
                _ACTIVE_PROCESS_SECRET_COUNTS.pop(secret, None)
            else:
                _ACTIVE_PROCESS_SECRET_COUNTS[secret] = count - 1
        _ACTIVE_PROCESS_SECRET_GENERATION += 1
