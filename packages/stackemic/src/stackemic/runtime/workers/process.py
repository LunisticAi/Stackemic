"""Start, stop, and kill one worker process."""

from __future__ import annotations

import multiprocessing
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from typing import Any, cast

STOP_GRACE_SECONDS = 2.0
STOP_KILL_TIMEOUT_SECONDS = 5.0


def held_revisions(application: Any) -> dict[str, str]:
    """The Factory revisions that this process runs, by Factory key."""

    factories = getattr(application, "factories", None)
    return {} if factories is None else dict(factories.revisions())


def revisions_for_worker(snapshots: Mapping[str, Any], held: Mapping[str, str]) -> dict[str, Any]:
    """Drop the revision data a worker already holds; the fingerprints always travel."""

    return {
        key: replace(snapshot, data=None) if held.get(key) == snapshot.fingerprint else snapshot
        for key, snapshot in snapshots.items()
    }


class WorkerProcess:
    """One spawned process with a bounded stop."""

    def __init__(self, process: Any) -> None:
        self.process = process
        self._stop_lock = threading.Lock()
        self._terminated = False

    @classmethod
    def spawn(cls, target: Callable[..., Any], args: Sequence[Any], *, name: str) -> WorkerProcess:
        process = multiprocessing.get_context("spawn").Process(
            target=target,
            args=tuple(args),
            name=name,
            daemon=False,
        )
        process.start()
        return cls(process)

    @property
    def pid(self) -> int | None:
        return cast("int | None", self.process.pid)

    @property
    def exitcode(self) -> int | None:
        return cast("int | None", self.process.exitcode)

    def is_alive(self) -> bool:
        return bool(self.process.is_alive())

    def request_stop(self) -> None:
        """Send the stop signal without waiting, so several workers exit together."""

        with self._stop_lock:
            if not self._terminated and self.process.is_alive():
                self.process.terminate()
                self._terminated = True

    def stop(self) -> None:
        """Stop the process: a stop signal, then a kill after the grace."""

        self.request_stop()
        with self._stop_lock:
            process = self.process
            if process.is_alive():
                process.join(STOP_GRACE_SECONDS)
            if process.is_alive():
                process.kill()
                process.join(STOP_KILL_TIMEOUT_SECONDS)


__all__ = [
    "STOP_GRACE_SECONDS",
    "STOP_KILL_TIMEOUT_SECONDS",
    "WorkerProcess",
    "held_revisions",
    "revisions_for_worker",
]
