"""Exclusive ownership lock for one application runtime service."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from stackemic.databases.file_lock import (
    ExclusiveFileLockError,
    exclusive_file_lock,
    exclusive_file_lock_is_held,
)


class ServiceLock:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._context: Any | None = None

    def acquire(self, *, timeout_seconds: float = 0.0) -> bool:
        context = exclusive_file_lock(
            self.path,
            payload=str(os.getpid()).encode("ascii"),
            timeout=timeout_seconds,
        )
        try:
            context.__enter__()
        except ExclusiveFileLockError as exc:
            if exc.reason == "locked":
                return False
            raise RuntimeError(str(exc)) from exc
        self._context = context
        return True

    def is_held(self) -> bool:
        """Report whether a runtime holds the lock, without taking ownership."""

        try:
            return exclusive_file_lock_is_held(self.path)
        except ExclusiveFileLockError as exc:
            raise RuntimeError(str(exc)) from exc

    def release(self) -> None:
        context = self._context
        if context is None:
            return
        self._context = None
        context.__exit__(None, None, None)


__all__ = ["ServiceLock"]
