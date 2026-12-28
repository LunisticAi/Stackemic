from __future__ import annotations

import json
import logging
import queue
import threading
import time
import warnings
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping

from stackemic._threads import isolated_thread
from stackemic.core.models.watch_targets import Folder, watcher_namespace_key

from .delivery import DeliveryResult, DeliveryStatus, DeliveryTracker, run_callback
from .folders import FolderHandle, FolderSubscription, FolderWatcherEvent, ScanKey
from .scanning import WATCH_POOL, ScannerPool, shares_files

_logger = logging.getLogger(__name__)


@dataclass
class WatcherSnapshot:
    path: Path | None = None
    exists: bool = False
    current: Any = None
    raw: str | None = None
    version: int = 0
    last_error: str | None = None
    mtime: float = 0.0
    mtime_ns: int = 0
    size: int = -1
    updated_at: datetime | None = None

    @classmethod
    def from_path(
        cls,
        path: str | Path,
        previous: WatcherSnapshot | None = None,
    ) -> WatcherSnapshot:
        path = Path(path)
        updated_at = datetime.now(timezone.utc)
        if not path.exists():
            if previous is not None and previous.path == path and not previous.exists:
                return previous
            next_version = (previous.version + 1) if previous else 1
            return cls(
                path=path,
                exists=False,
                current=previous.current if previous else None,
                raw=previous.raw if previous else None,
                version=next_version,
                last_error=f"Path does not exist: {path}",
                updated_at=updated_at,
            )
        next_version = (previous.version + 1) if previous else 1
        mtime = 0.0
        mtime_ns = 0
        size = -1
        try:
            stat = path.stat()
            mtime, mtime_ns, size = stat.st_mtime, stat.st_mtime_ns, stat.st_size
            if (
                previous is not None
                and previous.path == path
                and previous.mtime_ns == mtime_ns
                and previous.size == size
                and previous.last_error is None
            ):
                return previous
            raw = path.read_text("utf-8")
        except (OSError, UnicodeDecodeError) as error:
            message = f"{type(error).__name__}: {error}"
            if (
                previous is not None
                and previous.path == path
                and previous.last_error == message
                and previous.mtime_ns == mtime_ns
                and previous.size == size
            ):
                return previous
            return cls(
                path=path,
                exists=path.exists(),
                current=previous.current if previous else None,
                raw=previous.raw if previous else None,
                version=next_version,
                last_error=message,
                mtime=mtime,
                mtime_ns=mtime_ns,
                size=size,
                updated_at=updated_at,
            )
        if path.suffix.lower() == ".json":
            try:
                data = json.loads(raw)
            except json.JSONDecodeError as e:
                return cls(
                    path=path,
                    exists=True,
                    current=previous.current if previous else None,
                    raw=raw,
                    version=next_version,
                    last_error=str(e),
                    mtime=mtime,
                    mtime_ns=mtime_ns,
                    size=size,
                    updated_at=updated_at,
                )
            return cls(
                path=path,
                exists=True,
                current=data,
                raw=raw,
                version=next_version,
                mtime=mtime,
                mtime_ns=mtime_ns,
                size=size,
                updated_at=updated_at,
            )
        return cls(
            path=path,
            exists=True,
            current=raw,
            raw=raw,
            version=next_version,
            mtime=mtime,
            mtime_ns=mtime_ns,
            size=size,
            updated_at=updated_at,
        )


@dataclass(frozen=True)
class WatcherEvent:
    name: str
    path: Path
    snapshot: WatcherSnapshot
    previous: WatcherSnapshot
    id: str
    attempt: int


class WatcherHandle:
    def __init__(
        self,
        path: str | Path,
        poll_interval: float = 5.0,
        base_path: str | Path | Callable[[], str | Path | None] | None = None,
        on_change: Callable[[WatcherEvent], Any] | None = None,
        name: str = "",
    ) -> None:
        self._name = str(name or "")
        self._path = Path(path)
        self._base_path = base_path
        self._poll_interval = poll_interval
        self._on_change = on_change
        self._snapshot: WatcherSnapshot | None = None
        self._acknowledged: WatcherSnapshot | None = None
        self._delivery = DeliveryTracker()
        self._lock = threading.Lock()
        self._running = False
        self._thread: threading.Thread | None = None
        self._stop_event = threading.Event()

    @property
    def path(self) -> Path:
        return self._resolve_path()

    @property
    def current(self) -> Any:
        snapshot = self.snapshot()
        return snapshot.current if snapshot is not None else None

    @property
    def raw(self) -> str | None:
        snapshot = self.snapshot()
        return snapshot.raw if snapshot is not None else None

    @property
    def last_error(self) -> str | None:
        """The read error of the file, else the error of the last failed delivery."""
        snapshot = self.snapshot()
        read_error = snapshot.last_error if snapshot is not None else None
        return read_error or self._delivery.error

    @property
    def version(self) -> int:
        snapshot = self.snapshot()
        return snapshot.version if snapshot is not None else 0

    @property
    def exists(self) -> bool:
        snapshot = self.snapshot()
        return bool(snapshot.exists) if snapshot is not None else False

    @property
    def running(self) -> bool:
        return self._running

    def configured_for(
        self,
        path: str | Path,
        *,
        poll_interval: float,
        base_path: str | Path | Callable[[], str | Path | None] | None,
    ) -> bool:
        base_matches = (
            self._base_path is base_path
            if callable(self._base_path) or callable(base_path)
            else self._base_path == base_path
        )
        return self._path == Path(path) and self._poll_interval == poll_interval and base_matches

    def rebind(self, on_change: Callable[[WatcherEvent], Any] | None) -> None:
        self._on_change = on_change

    def snapshot(self) -> WatcherSnapshot | None:
        with self._lock:
            return self._snapshot

    def refresh(self) -> WatcherSnapshot:
        """Read the file again. This never runs the change callback (see poll)."""
        with self._lock:
            snapshot = WatcherSnapshot.from_path(self._resolve_path(), self._snapshot)
            self._snapshot = snapshot
            if self._acknowledged is None:
                self._acknowledged = snapshot
        return snapshot

    def poll(self) -> WatcherSnapshot:
        """Read the file again and deliver a pending change to the callback.

        The acknowledged snapshot moves forward only when the callback succeeds. A failed
        change is offered again after a backoff.
        """
        snapshot = self.refresh()
        self._deliver_pending()
        return snapshot

    def acknowledge(self) -> None:
        """Skip the pending change: the current snapshot becomes the acknowledged one."""
        with self._lock:
            if self._snapshot is not None:
                self._acknowledged = self._snapshot
            self._delivery.clear()

    @property
    def delivery(self) -> DeliveryStatus:
        with self._lock:
            pending = self._pending(self._acknowledged, self._snapshot)
            return self._delivery.status(1 if pending else 0)

    @staticmethod
    def _pending(previous: WatcherSnapshot | None, snapshot: WatcherSnapshot | None) -> bool:
        if previous is None or snapshot is None or snapshot is previous:
            return False
        if previous.exists and not snapshot.exists:
            return True
        return snapshot.last_error is None and (
            previous.last_error is not None
            or snapshot.exists != previous.exists
            or snapshot.current != previous.current
        )

    def _deliver_pending(self) -> None:
        now = time.monotonic()
        with self._lock:
            previous, snapshot = self._acknowledged, self._snapshot
            callback = self._on_change
            if not self._pending(previous, snapshot):
                if self._delivery.in_flight is None:
                    self._delivery.clear()
                return
            assert previous is not None and snapshot is not None
            if callback is None:
                self._acknowledged = snapshot
                return
            if not self._delivery.ready(now):
                return
            event = WatcherEvent(
                name=self._name,
                path=snapshot.path or self._resolve_path(),
                snapshot=snapshot,
                previous=previous,
                id=self._delivery.event_id((previous.version, snapshot.exists, snapshot.raw)),
                attempt=self._delivery.attempt,
            )
            self._delivery.begin(event)

        def done(result: DeliveryResult) -> None:
            with self._lock:
                if self._delivery.finish(event, result, time.monotonic()):
                    self._acknowledged = event.snapshot

        result = run_callback(callback, event, self._name or str(self._path), on_done=done)
        if result is not None:
            done(result)

    def _resolve_path(self) -> Path:
        path = self._path.expanduser()
        if path.is_absolute():
            return path
        base_path = self._base_path() if callable(self._base_path) else self._base_path
        if base_path is None:
            return path
        return Path(base_path).expanduser().resolve() / path

    def start(self) -> None:
        if self._running:
            return
        self._stop_event.clear()
        self._safe_refresh()
        self._thread = isolated_thread(self._poll_loop, name="stackemic-watch-poll")
        self._thread.start()
        self._running = True

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=2)
        self._running = False

    def _safe_refresh(self) -> WatcherSnapshot | None:
        try:
            return self.refresh()
        except Exception:
            _logger.exception("Watcher refresh failed for %s", self._name or self._path)
            return self.snapshot()

    def _safe_poll(self) -> None:
        try:
            self.poll()
        except Exception:
            _logger.exception("Watcher refresh failed for %s", self._name or self._path)

    def _poll_loop(self) -> None:
        while not self._stop_event.is_set():
            self._safe_poll()
            self._stop_event.wait(self._poll_interval)


class WatcherOverlapError(ValueError):
    """Folder watchers overlap and one of them asked for an error."""


@dataclass(frozen=True)
class WatcherOverlap:
    kind: str
    first: str
    second: str
    display: str
    strict: bool

    @property
    def message(self) -> str:
        return f"Folder watchers {self.first} and {self.second} overlap ({self.kind}) on {self.display}"


def report_overlaps(
    overlaps: Iterable[WatcherOverlap],
    *,
    boot: bool,
    seen: set[tuple[str, str, str]] | None = None,
) -> None:
    """Warn about overlaps at boot (UserWarning) or at runtime (log); raise for strict ones."""
    for overlap in overlaps:
        if overlap.strict:
            raise WatcherOverlapError(overlap.message)
        identity = (overlap.kind, overlap.first, overlap.second)
        if boot:
            warnings.warn(overlap.message, UserWarning, stacklevel=3)
        elif seen is None or identity not in seen:
            _logger.warning(overlap.message)
        if seen is not None:
            seen.add(identity)


class WatcherRegistry:
    def __init__(
        self,
        base_path: str | Path | Callable[[], str | Path | None] | None = None,
        *,
        pool: ScannerPool | None = None,
    ) -> None:
        self._handles: dict[str, WatcherHandle | FolderHandle] = {}
        self._namespaces: dict[str, tuple[str, str]] = {}
        self._base_path = base_path
        self._lock = threading.Lock()
        self._active = False
        self._loader: Callable[[], None] | None = None
        self._loaded = False
        self._load_lock = threading.RLock()
        self._pool = pool if pool is not None else WATCH_POOL
        self._folder_resolver: Callable[[Folder], ScanKey] | None = None
        self._queue: queue.SimpleQueue[
            tuple[FolderHandle, FolderSubscription, FolderWatcherEvent] | None
        ] = queue.SimpleQueue()
        self._delivery: threading.Thread | None = None
        self._duplicates: list[WatcherOverlap] = []
        self._target_ids: dict[str, str] = {}
        self.reported: set[tuple[str, str, str]] = set()
        self._folder_stop_hook: Callable[[str], None] | None = None

    def set_folder_stop_hook(self, hook: Callable[[str], None] | None) -> None:
        """Set the function called with the name of a folder handle that stopped."""
        self._folder_stop_hook = hook

    def set_loader(self, loader: Callable[[], None] | None) -> None:
        """Set the function that registers the declared watchers on first use."""
        self._loader = loader
        self._loaded = False

    def set_folder_resolver(self, resolver: Callable[[Folder], ScanKey] | None) -> None:
        """Set the function that maps a Folder to the tree that the scanner walks."""
        self._folder_resolver = resolver

    def ensure_loaded(self) -> None:
        if self._loaded or self._loader is None:
            return
        with self._load_lock:
            if self._loaded:
                return
            self._loaded = True
            try:
                self._loader()
            except BaseException:
                self._loaded = False
                raise

    def set_base_path(
        self,
        base_path: str | Path | Callable[[], str | Path | None] | None,
    ) -> None:
        self._base_path = base_path

    def register(
        self,
        name: str,
        path: str | Path | Folder,
        poll_interval: float = 5.0,
        base_path: str | Path | Callable[[], str | Path | None] | None = None,
        on_change: Callable[[Any], Any] | None = None,
        namespace: tuple[str, str] | None = None,
        *,
        resolve_key: Callable[[], ScanKey] | None = None,
        target_id: str | None = None,
    ) -> WatcherHandle | FolderHandle:
        if isinstance(path, Folder):
            return self._register_folder(
                name, path, on_change, namespace, resolve_key=resolve_key, target_id=target_id
            )
        resolved_base_path = base_path if base_path is not None else self._base_path
        probe = WatcherHandle(path, base_path=resolved_base_path, name=name)
        if probe.path.is_dir():
            raise ValueError(f"Watcher {name!r} path is a folder; use Folder(...): {probe.path}")
        handle = WatcherHandle(
            path,
            poll_interval=poll_interval,
            base_path=resolved_base_path,
            on_change=on_change,
            name=name,
        )
        with self._lock:
            previous = self._handles.get(name)
            self._handles[name] = handle
            if target_id is None:
                self._target_ids.pop(name, None)
            else:
                self._target_ids[name] = target_id
            if namespace is None:
                self._namespaces.pop(name, None)
            else:
                self._namespaces[name] = namespace
            should_start = self._active
        if previous is not None:
            self._release(name, previous)
        if should_start:
            handle.start()
        return handle

    def _register_folder(
        self,
        name: str,
        folder: Folder,
        on_change: Callable[[Any], Any] | None,
        namespace: tuple[str, str] | None,
        *,
        resolve_key: Callable[[], ScanKey] | None,
        target_id: str | None,
    ) -> FolderHandle:
        key = self._resolve_folder(folder, resolve_key)
        with self._lock:
            previous = self._handles.get(name)
        if previous is not None:
            self._release(name, previous)
        with self._lock:
            twin = None
            if target_id is not None:
                twin = next(
                    (
                        handle
                        for handle in set(self._handles.values())
                        if isinstance(handle, FolderHandle)
                        and handle.target == target_id
                        and handle.configured_for(folder, key)
                    ),
                    None,
                )
            if twin is not None:
                twin.owners.add(name)
                self._handles[name] = twin
                self._set_scope(name, namespace)
                overlap = WatcherOverlap(
                    "duplicate",
                    sorted(twin.owners - {name})[0],
                    name,
                    twin.display,
                    folder.overlap == "error",
                )
                self._duplicates.append(overlap)
                self.reported.add((overlap.kind, overlap.first, overlap.second))
                should_start = self._active
                handle = twin
            else:
                handle = FolderHandle(
                    name,
                    folder,
                    key=key,
                    on_change=on_change,
                    target=target_id,
                    pool=self._pool,
                    enqueue=self._enqueue,
                )
                self._handles[name] = handle
                self._set_scope(name, namespace)
                should_start = self._active
        if twin is not None:
            _logger.warning(overlap.message)
        if should_start:
            self._start_handle(handle)
        return handle

    def _set_scope(self, name: str, namespace: tuple[str, str] | None) -> None:
        if namespace is None:
            self._namespaces.pop(name, None)
        else:
            self._namespaces[name] = namespace

    def _resolve_folder(self, folder: Folder, resolve_key: Callable[[], ScanKey] | None) -> ScanKey:
        """The tree to scan: a resolver gives the place, and the folder gives the depth."""
        if resolve_key is not None:
            key = resolve_key()
        elif self._folder_resolver is not None:
            key = self._folder_resolver(folder)
        else:
            raise RuntimeError("No folder resolver is set; folder watchers need a files location.")
        return replace(key, recursive=folder.recursive)

    def _release(self, name: str, handle: WatcherHandle | FolderHandle) -> None:
        with self._lock:
            kept = [d for d in self._duplicates if name not in (d.first, d.second)]
            for dropped in self._duplicates:
                if dropped not in kept:
                    self.reported.discard((dropped.kind, dropped.first, dropped.second))
            self._duplicates = kept
        if isinstance(handle, FolderHandle):
            handle.owners.discard(name)
            if not handle.owners:
                handle.stop()
                self._folder_stopped(handle)
        elif handle.running:
            handle.stop()

    def _folder_stopped(self, handle: FolderHandle) -> None:
        hook = self._folder_stop_hook
        if hook is not None:
            try:
                hook(handle.name)
            except Exception:
                _logger.exception("Folder watcher stop hook failed for %s", handle.name)

    def _enqueue(
        self, handle: FolderHandle, subscription: FolderSubscription, event: FolderWatcherEvent
    ) -> None:
        self._queue.put((handle, subscription, event))

    def _start_handle(self, handle: WatcherHandle | FolderHandle) -> None:
        if isinstance(handle, FolderHandle):
            self._ensure_delivery()
        handle.start()

    def _ensure_delivery(self) -> None:
        with self._lock:
            if self._delivery is not None and self._delivery.is_alive():
                return
            self._delivery = isolated_thread(self._delivery_loop, name="stackemic-watch-delivery")
            self._delivery.start()

    def _delivery_loop(self) -> None:
        while True:
            item = self._queue.get()
            if item is None:
                return
            handle, subscription, event = item
            try:
                handle.deliver(subscription, event)
            except Exception as error:
                _logger.exception("Folder watcher delivery failed for %s", handle.name)
                subscription.finish(
                    event,
                    DeliveryResult("failed", f"{type(error).__name__}: {error}"),
                    time.monotonic(),
                )

    def _stop_delivery(self) -> None:
        with self._lock:
            thread, self._delivery = self._delivery, None
        if thread is not None and thread.is_alive():
            self._queue.put(None)
            thread.join(timeout=2)

    def sync(
        self,
        namespace: str,
        targets: Mapping[str, str | Path | Folder],
        *,
        poll_interval: float = 5.0,
        base_path: str | Path | Callable[[], str | Path | None] | None = None,
        callbacks: Mapping[str, Callable[[Any], Any] | None] | None = None,
        application_id: str | None = None,
        target_ids: Mapping[str, str] | None = None,
    ) -> dict[str, WatcherHandle | FolderHandle]:
        namespace = str(namespace).strip()
        if not namespace:
            raise ValueError("Watcher namespace cannot be empty.")
        expected = {str(name): path for name, path in targets.items()}
        scope = (application_id or "root", namespace)
        expected_registry_names = {
            watcher_namespace_key(application_id, namespace, name) for name in expected
        }
        with self._lock:
            stale = [
                name
                for name, registered_namespace in self._namespaces.items()
                if registered_namespace == scope and name not in expected_registry_names
            ]
        for name in stale:
            self.unregister(name)

        resolved_base_path = base_path if base_path is not None else self._base_path
        callbacks = callbacks or {}
        synced: dict[str, WatcherHandle | FolderHandle] = {}
        for name, path in expected.items():
            registry_name = watcher_namespace_key(application_id, namespace, name)
            callback = callbacks.get(name)
            handle = self.get(registry_name)
            if handle is not None and self._configured(
                handle, path, poll_interval, resolved_base_path
            ):
                handle.rebind(callback)
                with self._lock:
                    self._namespaces[registry_name] = scope
                    should_start = self._active
                if should_start and not handle.running:
                    self._start_handle(handle)
                synced[name] = handle
                continue

            synced[name] = self.register(
                registry_name,
                path,
                poll_interval=poll_interval,
                base_path=resolved_base_path,
                on_change=callback,
                namespace=scope,
                target_id=(target_ids or {}).get(name),
            )
        return synced

    def _configured(
        self,
        handle: WatcherHandle | FolderHandle,
        path: str | Path | Folder,
        poll_interval: float,
        base_path: str | Path | Callable[[], str | Path | None] | None,
    ) -> bool:
        if isinstance(path, Folder):
            if not isinstance(handle, FolderHandle):
                return False
            return handle.configured_for(path, self._resolve_folder(path, None))
        if isinstance(handle, FolderHandle):
            return False
        return handle.configured_for(path, poll_interval=poll_interval, base_path=base_path)

    def unregister(self, name: str) -> None:
        with self._lock:
            handle = self._handles.pop(name, None)
            self._namespaces.pop(name, None)
            self._target_ids.pop(name, None)
        if handle is not None:
            self._release(name, handle)

    def require(self, name: str) -> WatcherHandle | FolderHandle:
        handle = self.get(name)
        if handle is None:
            raise KeyError(name)
        return handle

    def get(self, name: str) -> WatcherHandle | FolderHandle | None:
        self.ensure_loaded()
        with self._lock:
            return self._handles.get(name)

    def snapshot(self, name: str) -> WatcherSnapshot | None:
        handle = self.get(name)
        return handle.snapshot() if isinstance(handle, WatcherHandle) else None

    def refresh(self, name: str) -> WatcherSnapshot:
        handle = self.require(name)
        if not isinstance(handle, WatcherHandle):
            raise TypeError(f"Watcher {name!r} watches a folder; it has no file snapshot.")
        return handle.refresh()

    def start(self, name: str | None = None) -> WatcherHandle | FolderHandle | None:
        if name is None:
            self.start_all()
            return None
        handle = self.require(name)
        self._start_handle(handle)
        return handle

    def stop(self, name: str | None = None) -> WatcherHandle | FolderHandle | None:
        if name is None:
            self.stop_all()
            return None
        handle = self.require(name)
        handle.stop()
        return handle

    def start_all(self) -> None:
        self.ensure_loaded()
        with self._lock:
            handles = list(dict.fromkeys(self._handles.values()))
            self._active = True
        for handle in handles:
            self._start_handle(handle)

    def stop_all(self) -> None:
        with self._lock:
            handles = list(dict.fromkeys(self._handles.values()))
            self._active = False
        for handle in handles:
            handle.stop()
            if isinstance(handle, FolderHandle):
                self._folder_stopped(handle)
        self._stop_delivery()

    @property
    def active(self) -> bool:
        with self._lock:
            return self._active

    def poll_all(self) -> None:
        """Read every file watcher now and deliver its pending change."""
        self.ensure_loaded()
        with self._lock:
            handles = [h for h in self._handles.values() if isinstance(h, WatcherHandle)]
        for handle in handles:
            handle._safe_poll()

    @property
    def handles(self) -> dict[str, WatcherHandle | FolderHandle]:
        self.ensure_loaded()
        with self._lock:
            return dict(self._handles)

    def overlaps(self) -> tuple[WatcherOverlap, ...]:
        self.ensure_loaded()
        with self._lock:
            handles = dict(self._handles)
            target_ids = dict(self._target_ids)
            duplicates = list(self._duplicates)
        found: list[WatcherOverlap] = list(duplicates)
        distinct = [h for h in dict.fromkeys(handles.values()) if isinstance(h, FolderHandle)]
        for index, first in enumerate(distinct):
            for second in distinct[index + 1 :]:
                if (
                    first.target is not None
                    and first.target == second.target
                    and shares_files(first.key, second.key)
                ):
                    found.append(
                        WatcherOverlap(
                            "double_delivery",
                            first.name,
                            second.name,
                            first.display,
                            first.folder.overlap == "error" or second.folder.overlap == "error",
                        )
                    )
        folder_handles = distinct
        for name, handle in handles.items():
            target = target_ids.get(name)
            if not isinstance(handle, WatcherHandle) or target is None:
                continue
            file_path = handle.path
            for folder_handle in folder_handles:
                if folder_handle.target != target:
                    continue
                try:
                    relative = file_path.relative_to(folder_handle.path)
                except ValueError:
                    continue
                if not folder_handle.folder.recursive and len(relative.parts) > 1:
                    continue
                found.append(
                    WatcherOverlap(
                        "double_delivery",
                        name,
                        folder_handle.name,
                        folder_handle.display,
                        folder_handle.folder.overlap == "error",
                    )
                )
        return tuple(found)

    def report_overlaps(self, *, boot: bool) -> None:
        report_overlaps(self.overlaps(), boot=boot, seen=self.reported)


__all__ = [
    "WatcherEvent",
    "WatcherHandle",
    "WatcherOverlap",
    "WatcherOverlapError",
    "WatcherRegistry",
    "WatcherSnapshot",
    "report_overlaps",
]
