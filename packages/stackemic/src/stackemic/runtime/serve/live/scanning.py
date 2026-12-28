"""One scanner thread per watched tree, shared by the folder subscriptions that it can serve."""

from __future__ import annotations

import logging
import threading
import time
from typing import Callable

from stackemic._threads import isolated_thread
from stackemic.files import disk
from stackemic.files.errors import FilePathError
from stackemic.files.paths import RESERVED_FIRST_SEGMENTS

from .delivery import DeliveryResult
from .folders import (
    FileState,
    FolderSubscription,
    FolderWatcherEvent,
    ScanKey,
    ScannerState,
    ScanView,
)

_logger = logging.getLogger(__name__)

Sink = Callable[[FolderSubscription, FolderWatcherEvent], None]


def _lists(scan: ScanKey, other: ScanKey) -> bool:
    """Whether a scan of `scan` lists the folder of `other`.

    The scan of a location root skips the reserved first segments, so it never lists
    a tenant folder.
    """
    if not scan.contains(other):
        return False
    return bool(scan.parts) or not other.parts or other.parts[0] not in RESERVED_FIRST_SEGMENTS


def hosts(scan: ScanKey, other: ScanKey) -> bool:
    """Whether the scanner of `scan` can serve a subscription on `other`.

    A direct-files subscription never uses a recursive scan: that scan opens the subfolders,
    and its size can put the subscription over its limit.
    """
    return scan.recursive == other.recursive and _lists(scan, other)


def shares_files(first: ScanKey, second: ScanKey) -> bool:
    """Whether one file can be in both trees, so that one change reaches both subscriptions."""
    return _lists(first, second) or _lists(second, first)


class Scanner:
    """Scans one tree each cycle, hashes changed files once, and feeds its subscriptions."""

    def __init__(self, key: ScanKey) -> None:
        self.key = key
        self._subscriptions: dict[FolderSubscription, Sink] = {}
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._hashes: dict[tuple[str, ...], tuple[int, int, FileState]] = {}

    @property
    def subscriptions(self) -> tuple[FolderSubscription, ...]:
        with self._lock:
            return tuple(self._subscriptions)

    @property
    def thread(self) -> threading.Thread | None:
        return self._thread

    def add(self, subscription: FolderSubscription, sink: Sink) -> None:
        with self._lock:
            self._subscriptions[subscription] = sink

    def remove(self, subscription: FolderSubscription) -> bool:
        """Remove a subscription; True when the scanner has none left."""
        with self._lock:
            self._subscriptions.pop(subscription, None)
            return not self._subscriptions

    def take_all(self) -> list[tuple[FolderSubscription, Sink]]:
        with self._lock:
            taken = list(self._subscriptions.items())
            self._subscriptions.clear()
            return taken

    def start(self) -> None:
        if self._thread is not None:
            return
        label = "/".join(self.key.parts)
        self._thread = isolated_thread(self._run, name=f"stackemic-watch:{self.key.root}/{label}")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        thread = self._thread
        if thread is not None and thread is not threading.current_thread() and thread.is_alive():
            thread.join(timeout=2)

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self.cycle()
            except Exception:
                _logger.exception("Folder scan failed for %s", self.key.path)
            with self._lock:
                intervals = [sub.folder.poll_interval for sub in self._subscriptions]
            self._stop.wait(min(intervals) if intervals else 1.0)

    def cycle(self) -> None:
        with self._lock:
            subscriptions = list(self._subscriptions.items())
        if not subscriptions:
            return
        limit = max(sub.folder.max_entries for sub, _ in subscriptions)
        try:
            raw = disk.scan(
                self.key.root, self.key.parts, limit=limit, recursive=self.key.recursive
            )
        except OSError as error:
            failed = ScanView({}, False, False, error=f"{type(error).__name__}: {error}")
            self._deliver(subscriptions, lambda _sub: failed)
            return
        state = ScannerState(
            self.key.parts,
            files=raw.files,
            dirs=raw.dirs,
            missing=raw.missing,
            over_limit=raw.over_limit,
            hasher=self._hash,
        )

        def view(sub: FolderSubscription) -> ScanView:
            try:
                return sub.view(state)
            except OSError as error:
                return ScanView({}, False, False, error=f"{type(error).__name__}: {error}")

        self._deliver(subscriptions, view)
        self._hashes = {parts: entry for parts, entry in self._hashes.items() if parts in raw.files}

    def _deliver(
        self,
        subscriptions: list[tuple[FolderSubscription, Sink]],
        view: Callable[[FolderSubscription], ScanView],
    ) -> None:
        now = time.monotonic()
        for subscription, sink in subscriptions:
            event = subscription.observe(view(subscription), now)
            if event is not None:
                try:
                    sink(subscription, event)
                except Exception as error:
                    _logger.exception("Folder event sink failed for %s", subscription.name)
                    subscription.finish(
                        event, DeliveryResult("failed", f"{type(error).__name__}: {error}"), now
                    )

    def _hash(self, parts: tuple[str, ...], mtime_ns: int, size: int) -> FileState | None:
        cached = self._hashes.get(parts)
        if cached is not None and cached[0] == mtime_ns and cached[1] == size:
            return cached[2]
        try:
            info = disk.digest(self.key.root, (*self.key.parts, *parts))
        except FilePathError:
            return None
        if info is None:
            return None
        file_state = FileState(sha256=info.sha256, size=info.size, mtime_ns=mtime_ns)
        self._hashes[parts] = (mtime_ns, size, file_state)
        return file_state


class ScannerPool:
    """The process-wide set of scanners. Identical trees share one; nested recursive trees nest."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._scanners: dict[ScanKey, Scanner] = {}

    @property
    def scanners(self) -> tuple[Scanner, ...]:
        with self._lock:
            return tuple(self._scanners.values())

    def attach(self, subscription: FolderSubscription, sink: Sink) -> None:
        key = subscription.key
        absorbed: list[Scanner] = []
        with self._lock:
            host = next(
                (scanner for scanner in self._scanners.values() if hosts(scanner.key, key)), None
            )
            if host is not None:
                host.add(subscription, sink)
                return
            scanner = Scanner(key)
            scanner.add(subscription, sink)
            for existing_key in list(self._scanners):
                if hosts(key, existing_key):
                    existing = self._scanners.pop(existing_key)
                    for moved, moved_sink in existing.take_all():
                        scanner.add(moved, moved_sink)
                    absorbed.append(existing)
            self._scanners[key] = scanner
            scanner.start()
        for existing in absorbed:
            existing.stop()

    def detach(self, subscription: FolderSubscription) -> None:
        stopped: Scanner | None = None
        with self._lock:
            for key, scanner in list(self._scanners.items()):
                if subscription in scanner.subscriptions:
                    if scanner.remove(subscription):
                        stopped = self._scanners.pop(key)
                    break
        if stopped is not None:
            stopped.stop()


WATCH_POOL = ScannerPool()

__all__ = ["ScanKey", "Scanner", "ScannerPool", "WATCH_POOL", "hosts", "shares_files"]
