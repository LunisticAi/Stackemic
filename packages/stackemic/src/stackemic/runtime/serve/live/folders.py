"""Folder watcher data types and the pure subscription logic."""

from __future__ import annotations

import logging
import threading
import time
import types
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Literal, Mapping

from stackemic.core.models.watch_targets import Folder, folder_selects

from .delivery import DeliveryResult, DeliveryStatus, DeliveryTracker, run_callback

_logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class FileState:
    sha256: str
    size: int
    mtime_ns: int


@dataclass(frozen=True)
class FileChange:
    path: str
    kind: Literal["added", "modified", "deleted"]
    sha256: str | None
    size: int | None


@dataclass(frozen=True)
class FolderWatcherEvent:
    name: str
    path: Path
    changes: tuple[FileChange, ...]
    files: Mapping[str, FileState]
    id: str
    attempt: int


@dataclass(frozen=True)
class ScanKey:
    """The tree that one scanner walks: a location root, segments below it, and its depth."""

    root: Path
    parts: tuple[str, ...] = ()
    recursive: bool = True

    def contains(self, other: ScanKey) -> bool:
        """Whether a walk of this tree lists the folder of `other`."""
        if self.root != other.root:
            return False
        if not self.recursive:
            return self.parts == other.parts
        return other.parts[: len(self.parts)] == self.parts

    @property
    def path(self) -> Path:
        return self.root.joinpath(*self.parts)


@dataclass(frozen=True)
class ScanView:
    """What one subscription sees of one scan."""

    files: Mapping[str, FileState]
    missing: bool
    over_limit: bool
    error: str | None = None


class ScannerState:
    """The result of one scanner cycle. Hashes are computed on demand and cached."""

    def __init__(
        self,
        key_parts: tuple[str, ...],
        *,
        files: Mapping[tuple[str, ...], tuple[int, int]],
        dirs: frozenset[tuple[str, ...]],
        missing: bool,
        over_limit: bool,
        hasher: Callable[[tuple[str, ...], int, int], FileState | None],
        error: str | None = None,
    ) -> None:
        self.key_parts = key_parts
        self.files = files
        self.dirs = dirs
        self.missing = missing
        self.over_limit = over_limit
        self.error = error
        self._hasher = hasher

    def file_state(self, parts: tuple[str, ...]) -> FileState | None:
        mtime_ns, size = self.files[parts]
        return self._hasher(parts, mtime_ns, size)


def diff_states(
    old: Mapping[str, FileState], new: Mapping[str, FileState]
) -> tuple[FileChange, ...]:
    """Added, modified, and deleted files, sorted by path. An mtime-only change is no change."""
    changes: list[FileChange] = []
    for path in sorted(old.keys() | new.keys()):
        before = old.get(path)
        after = new.get(path)
        if before is None and after is not None:
            changes.append(FileChange(path, "added", after.sha256, after.size))
        elif after is None and before is not None:
            changes.append(FileChange(path, "deleted", None, None))
        elif before is not None and after is not None:
            if (before.sha256, before.size) != (after.sha256, after.size):
                changes.append(FileChange(path, "modified", after.sha256, after.size))
    return tuple(changes)


class FolderSubscription:
    """One watcher on one folder: its baseline, filters, settle timers, and last error."""

    def __init__(
        self,
        *,
        name: str,
        folder: Folder,
        key: ScanKey,
        display: str,
        target: str | None = None,
    ) -> None:
        self.name = name
        self.folder = folder
        self.key = key
        self.display = display
        self.target = target
        self._lock = threading.Lock()
        self._baseline: dict[str, FileState] | None = None
        self._last_diff: tuple[FileChange, ...] = ()
        self._changed_at: float | None = None
        self._first_change_at: float | None = None
        self._scan_error: str | None = None
        self._version = 0
        self._delivery = DeliveryTracker()
        self._current: dict[str, FileState] | None = None
        self._pending_changes = 0

    @property
    def last_error(self) -> str | None:
        """The scan error, else the error of the last failed delivery."""
        return self._scan_error or self._delivery.error

    @property
    def delivery(self) -> DeliveryStatus:
        with self._lock:
            return self._delivery.status(self._pending_changes)

    @property
    def version(self) -> int:
        return self._version

    @property
    def warm(self) -> bool:
        """True once the first good scan set the baseline."""
        return self._baseline is not None

    @property
    def files(self) -> Mapping[str, FileState]:
        with self._lock:
            return types.MappingProxyType(dict(self._baseline or {}))

    def view(self, state: ScannerState) -> ScanView:
        if state.error is not None:
            return ScanView({}, False, False, error=state.error)
        prefix = self.key.parts[len(state.key_parts) :]
        missing = state.missing or (bool(prefix) and prefix not in state.dirs)
        if missing:
            return ScanView({}, True, False)
        depth = len(prefix)
        selected: list[tuple[str, tuple[str, ...]]] = []
        for parts in state.files:
            if len(parts) <= depth or parts[:depth] != prefix:
                continue
            relative = "/".join(parts[depth:])
            if folder_selects(self.folder, relative):
                selected.append((relative, parts))
        if state.over_limit or len(selected) > self.folder.max_entries:
            return ScanView({}, False, True)
        files: dict[str, FileState] = {}
        for relative, parts in selected:
            file_state = state.file_state(parts)
            if file_state is not None:
                files[relative] = file_state
        return ScanView(types.MappingProxyType(files), False, False)

    def observe(self, view: ScanView, now: float) -> FolderWatcherEvent | None:
        """Compare a scan with the acknowledged baseline; return a settled change set.

        The baseline moves forward only when the callback acknowledges the event
        (see finish). Until then the change set stays pending and is offered again.
        """
        with self._lock:
            before = self.last_error
            self._scan_error = self._error_for(view)
            if self._scan_error is not None:
                if view.missing and self._baseline is None:
                    # A folder that does not exist yet starts empty: its first files are changes.
                    self._baseline = {}
                self._bump_if_changed(before)
                return None
            files = {} if view.missing else dict(view.files)
            self._current = files
            if self._baseline is None:
                self._baseline = files
                self._bump_if_changed(before)
                return None
            diff = diff_states(self._baseline, files)
            self._pending_changes = len(diff)
            if not diff:
                self._reset_timers()
                if self._delivery.in_flight is None:
                    self._delivery.clear()
                self._bump_if_changed(before)
                return None
            self._bump_if_changed(before)
            if diff != self._last_diff:
                self._last_diff = diff
                self._changed_at = now
                if self._first_change_at is None:
                    self._first_change_at = now
            assert self._changed_at is not None and self._first_change_at is not None
            settled = now - self._changed_at >= self.folder.settle_seconds
            overdue = now - self._first_change_at >= self.folder.max_settle_seconds
            if not (settled or overdue) or not self._delivery.ready(now):
                return None
            event = FolderWatcherEvent(
                name=self.name,
                path=self.key.path,
                changes=diff,
                files=types.MappingProxyType(dict(files)),
                id=self._delivery.event_id(diff),
                attempt=self._delivery.attempt,
            )
            self._delivery.begin(event)
            return event

    def finish(self, event: FolderWatcherEvent, result: DeliveryResult, now: float) -> None:
        """Record the outcome of a delivered event. Success moves the baseline forward."""
        with self._lock:
            before = self.last_error
            if self._delivery.finish(event, result, now):
                self._baseline = dict(event.files)
                self._reset_timers()
                self._version += 1
                current = self._current if self._current is not None else self._baseline
                self._pending_changes = len(diff_states(self._baseline, current))
            self._bump_if_changed(before)

    def acknowledge(self) -> None:
        """Skip the pending change set: the last good scan becomes the baseline."""
        with self._lock:
            before = self.last_error
            if self._current is not None:
                self._baseline = dict(self._current)
                self._version += 1
            self._delivery.clear()
            self._reset_timers()
            self._pending_changes = 0
            self._bump_if_changed(before)

    def _bump_if_changed(self, before: str | None) -> None:
        if self.last_error != before:
            self._version += 1

    def _error_for(self, view: ScanView) -> str | None:
        if view.error is not None:
            return view.error
        if view.over_limit:
            return f"Folder has more than {self.folder.max_entries} entries: {self.display}"
        if view.missing and self.folder.missing == "hold":
            return f"Folder does not exist: {self.display}"
        return None

    def _reset_timers(self) -> None:
        self._last_diff = ()
        self._changed_at = None
        self._first_change_at = None


class FolderHandle:
    """The object behind ``self.watchers.<name>`` for a watched folder."""

    def __init__(
        self,
        name: str,
        folder: Folder,
        *,
        key: ScanKey,
        on_change: Callable[[FolderWatcherEvent], Any] | None,
        target: str | None,
        pool: Any,
        enqueue: Callable[[FolderHandle, FolderSubscription, FolderWatcherEvent], None],
    ) -> None:
        self.name = name
        self.folder = folder
        self.key = key
        self.target = target
        self.owners: set[str] = {name}
        self._on_change = on_change
        self._pool = pool
        self._enqueue = enqueue
        self._subscription: FolderSubscription | None = None
        self._lock = threading.Lock()

    @property
    def path(self) -> Path:
        return self.key.path

    @property
    def display(self) -> str:
        return f"{self.folder.location}:{self.folder.path or '.'}"

    @property
    def subscription(self) -> FolderSubscription | None:
        return self._subscription

    @property
    def files(self) -> Mapping[str, FileState]:
        subscription = self._subscription
        return subscription.files if subscription is not None else types.MappingProxyType({})

    @property
    def last_error(self) -> str | None:
        subscription = self._subscription
        return subscription.last_error if subscription is not None else None

    @property
    def version(self) -> int:
        subscription = self._subscription
        return subscription.version if subscription is not None else 0

    @property
    def delivery(self) -> DeliveryStatus:
        subscription = self._subscription
        return subscription.delivery if subscription is not None else DeliveryStatus()

    def acknowledge(self) -> None:
        """Skip the pending change set; the next change set starts from the disk as it is."""
        subscription = self._subscription
        if subscription is not None:
            subscription.acknowledge()

    @property
    def running(self) -> bool:
        return self._subscription is not None

    @property
    def warm(self) -> bool:
        subscription = self._subscription
        return subscription is not None and subscription.warm

    def configured_for(self, target: Folder, key: ScanKey) -> bool:
        return self.folder == target and self.key == key

    def rebind(self, on_change: Callable[[FolderWatcherEvent], Any] | None) -> None:
        self._on_change = on_change

    def start(self) -> None:
        with self._lock:
            if self._subscription is not None:
                return
            subscription = FolderSubscription(
                name=self.name,
                folder=self.folder,
                key=self.key,
                display=self.display,
                target=self.target,
            )
            self._pool.attach(subscription, lambda sub, event: self._enqueue(self, sub, event))
            self._subscription = subscription

    def stop(self) -> None:
        with self._lock:
            subscription, self._subscription = self._subscription, None
        if subscription is not None:
            self._pool.detach(subscription)

    def deliver(self, subscription: FolderSubscription, event: FolderWatcherEvent) -> None:
        """Run the callback for one event and record the outcome on its subscription."""
        callback = self._on_change

        def done(result: DeliveryResult) -> None:
            subscription.finish(event, result, time.monotonic())

        if callback is None:
            done(DeliveryResult("delivered"))
            return
        result = run_callback(callback, event, self.name, on_done=done)
        if result is not None:
            done(result)


__all__ = [
    "FileChange",
    "FolderHandle",
    "FileState",
    "FolderSubscription",
    "FolderWatcherEvent",
    "ScanKey",
    "ScanView",
    "ScannerState",
    "diff_states",
]
