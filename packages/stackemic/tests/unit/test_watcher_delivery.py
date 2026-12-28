from __future__ import annotations

import asyncio
import logging
import threading
import time
from pathlib import Path

import pytest
from stackemic.core.models.watch_targets import Folder
from stackemic.runtime.serve.live import delivery
from stackemic.runtime.serve.live.delivery import (
    DeliveryDeferred,
    DeliveryResult,
    DeliveryTracker,
    run_callback,
)
from stackemic.runtime.serve.live.folders import (
    FileState,
    FolderSubscription,
    ScanKey,
    ScanView,
)
from stackemic.runtime.serve.live.scanning import ScannerPool
from stackemic.runtime.serve.live.watchers import WatcherHandle, WatcherRegistry

DELIVERED = DeliveryResult("delivered")
DEFERRED = DeliveryResult("deferred")


def _failed(message: str = "RuntimeError: boom") -> DeliveryResult:
    return DeliveryResult("failed", message)


def _files(**files: str) -> dict[str, FileState]:
    return {path: FileState(sha256=sha, size=len(sha), mtime_ns=1) for path, sha in files.items()}


def _view(files: dict[str, FileState]) -> ScanView:
    return ScanView(files, False, False)


def _sub(name: str = "w") -> FolderSubscription:
    folder = Folder("p", settle_seconds=1.0, max_settle_seconds=5.0)
    return FolderSubscription(
        name=name, folder=folder, key=ScanKey(Path("/r"), ("p",)), display="project:p"
    )


def _first_event(sub: FolderSubscription, files: dict[str, FileState]):
    sub.observe(_view({}), 0.0)
    assert sub.observe(_view(files), 1.0) is None
    event = sub.observe(_view(files), 2.5)
    assert event is not None
    return event


# The delivery state of a folder subscription


def test_a_failed_delivery_keeps_the_change_set_and_offers_it_again() -> None:
    sub = _sub()
    files = _files(a="h1")
    event = _first_event(sub, files)
    sub.finish(event, _failed(), 2.5)
    assert dict(sub.files) == {}
    assert sub.observe(_view(files), 3.0) is None  # backoff: 1 s after the first failure
    again = sub.observe(_view(files), 3.6)
    assert again is not None
    assert again.changes == event.changes
    assert again.id == event.id
    assert (event.attempt, again.attempt) == (1, 2)
    sub.finish(again, DELIVERED, 3.6)
    assert dict(sub.files) == files
    assert sub.observe(_view(files), 20.0) is None


def test_a_failure_is_visible_until_the_next_success() -> None:
    sub = _sub()
    event = _first_event(sub, _files(a="h1"))
    version = sub.version
    sub.finish(event, _failed("JobIdempotencyConflict: reserved"), 2.5)
    status = sub.delivery
    assert sub.last_error == "JobIdempotencyConflict: reserved"
    assert sub.version == version + 1
    assert status.failures == 1
    assert status.error == "JobIdempotencyConflict: reserved"
    assert status.pending_changes == 1
    assert status.last_failure_at is not None
    assert status.next_attempt_at is not None and status.next_attempt_at > status.last_failure_at
    again = sub.observe(_view(_files(a="h1")), 4.0)
    sub.finish(again, DELIVERED, 4.0)
    assert sub.last_error is None
    assert sub.delivery.failures == 0
    assert sub.delivery.error is None
    assert sub.delivery.pending_changes == 0


def test_a_scan_error_comes_before_a_delivery_error() -> None:
    sub = _sub()
    event = _first_event(sub, _files(a="h1"))
    sub.finish(event, _failed("RuntimeError: boom"), 2.5)
    sub.observe(ScanView({}, False, False, error="PermissionError: x"), 3.0)
    assert sub.last_error == "PermissionError: x"
    assert sub.delivery.error == "RuntimeError: boom"


def test_changes_during_a_retry_join_the_pending_set_with_a_new_id() -> None:
    sub = _sub()
    event = _first_event(sub, _files(a="h1"))
    sub.finish(event, _failed(), 2.5)
    grown = _files(a="h1", b="h2")
    assert sub.observe(_view(grown), 4.0) is None  # the set changed: it settles again
    again = sub.observe(_view(grown), 5.5)
    assert again is not None
    assert [change.path for change in again.changes] == ["a", "b"]
    assert again.id != event.id


def test_a_pending_set_that_disappears_clears_the_error() -> None:
    sub = _sub()
    event = _first_event(sub, _files(a="h1"))
    sub.finish(event, _failed(), 2.5)
    assert sub.observe(_view({}), 4.0) is None
    assert sub.last_error is None
    assert sub.delivery.failures == 0
    assert sub.delivery.pending_changes == 0


def test_no_second_event_while_one_is_in_flight() -> None:
    sub = _sub()
    event = _first_event(sub, _files(a="h1"))
    assert sub.observe(_view(_files(a="h1")), 10.0) is None
    sub.finish(event, DELIVERED, 10.0)
    assert sub.observe(_view(_files(a="h1")), 11.0) is None


def test_a_deferred_delivery_is_not_an_error_and_is_offered_on_the_next_scan() -> None:
    sub = _sub()
    files = _files(a="h1")
    event = _first_event(sub, files)
    sub.finish(event, DEFERRED, 2.5)
    assert sub.last_error is None
    assert sub.delivery.failures == 0
    assert dict(sub.files) == {}
    again = sub.observe(_view(files), 2.6)
    assert again is not None and again.id == event.id and again.attempt == 1


def test_two_processes_give_different_ids_for_the_same_change() -> None:
    first = _first_event(_sub(), _files(a="h1"))
    second = _first_event(_sub(), _files(a="h1"))
    assert first.changes == second.changes
    assert first.id != second.id


def test_acknowledge_skips_the_pending_set_and_ignores_a_late_finish() -> None:
    sub = _sub()
    files = _files(a="h1")
    event = _first_event(sub, files)
    sub.finish(event, _failed(), 2.5)
    again = sub.observe(_view(files), 4.0)
    sub.acknowledge()
    assert dict(sub.files) == files
    assert sub.last_error is None
    sub.finish(again, _failed(), 4.0)
    assert sub.delivery.failures == 0
    assert sub.observe(_view(files), 30.0) is None


def test_backoff_doubles_and_stops_at_the_maximum(monkeypatch) -> None:
    monkeypatch.setattr(delivery, "RETRY_INITIAL_SECONDS", 1.0)
    monkeypatch.setattr(delivery, "RETRY_MAX_SECONDS", 5.0)
    tracker = DeliveryTracker()
    delays = []
    for _ in range(5):
        token = object()
        assert tracker.ready(0.0) or tracker.retry_at is not None
        tracker.begin(token)
        tracker.finish(token, _failed(), 0.0)
        delays.append(tracker.retry_at)
    assert delays == [1.0, 2.0, 4.0, 5.0, 5.0]
    assert tracker.ready(4.9) is False
    assert tracker.ready(5.0) is True


# Running a callback


def test_the_delivery_types_are_public() -> None:
    import stackemic

    assert stackemic.DeliveryDeferred is DeliveryDeferred
    assert stackemic.DeliveryStatus is delivery.DeliveryStatus


def test_run_callback_reports_each_outcome(caplog) -> None:
    def boom(_event):
        raise ValueError("bad")

    def defer(_event):
        raise DeliveryDeferred()

    assert run_callback(lambda _event: None, object(), "w") == DELIVERED
    assert run_callback(defer, object(), "w") == DEFERRED
    with caplog.at_level(logging.ERROR):
        assert run_callback(boom, object(), "w") == DeliveryResult("failed", "ValueError: bad")
    assert "Watcher change callback failed for w" in caplog.text


def test_run_callback_awaits_a_coroutine_and_reports_its_failure(caplog) -> None:
    calls = []

    async def ok(event):
        await asyncio.sleep(0)
        calls.append(event)

    async def boom(_event):
        await asyncio.sleep(0)
        raise ValueError("async bad")

    assert run_callback(ok, "e", "w") == DELIVERED
    assert calls == ["e"]
    with caplog.at_level(logging.ERROR):
        assert run_callback(boom, "e", "w") == DeliveryResult("failed", "ValueError: async bad")
    assert "async bad" in caplog.text


def test_on_a_running_loop_a_coroutine_becomes_a_kept_task_that_reports_its_outcome(
    caplog,
) -> None:
    outcomes: list[DeliveryResult] = []

    async def boom(_event):
        await asyncio.sleep(0)
        raise ValueError("on the loop")

    async def ok(_event):
        await asyncio.sleep(0)

    async def main() -> None:
        assert run_callback(boom, "e", "w", on_done=outcomes.append) is None
        assert len(delivery._TASKS) == 1
        assert run_callback(ok, "e", "w", on_done=outcomes.append) is None
        for _ in range(20):
            await asyncio.sleep(0)
        assert delivery._TASKS == set()

    with caplog.at_level(logging.ERROR):
        asyncio.run(main())
    assert outcomes == [DeliveryResult("failed", "ValueError: on the loop"), DELIVERED]
    assert "on the loop" in caplog.text


def test_a_file_change_polled_on_a_running_loop_is_retried_after_its_task_fails(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setattr(delivery, "RETRY_INITIAL_SECONDS", 0.0)
    path = tmp_path / "cfg.json"
    path.write_text('{"n": 1}')
    events: list = []

    async def record(event) -> None:
        events.append(event)
        if len(events) == 1:
            raise RuntimeError("busy")

    handle = WatcherHandle(path, on_change=record, name="cfg")
    handle.refresh()
    path.write_text('{"n": 22}')

    async def main() -> None:
        handle.poll()
        for _ in range(20):
            await asyncio.sleep(0)
        assert handle.delivery.failures == 1
        handle.poll()
        for _ in range(20):
            await asyncio.sleep(0)

    asyncio.run(main())
    assert len(events) == 2
    assert events[1].id == events[0].id
    assert handle.last_error is None


# End to end through the registry and a real folder


def _wait(predicate, timeout: float = 6.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


@pytest.fixture
def env(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(delivery, "RETRY_INITIAL_SECONDS", 0.05)
    pool = ScannerPool()
    registry = WatcherRegistry(pool=pool)
    registry.set_folder_resolver(
        lambda folder: ScanKey(tmp_path, tuple(folder.path.split("/")) if folder.path else ())
    )
    (tmp_path / "projects").mkdir()
    yield tmp_path, registry
    registry.stop_all()
    for scanner in pool.scanners:
        scanner.stop()


def _folder() -> Folder:
    return Folder("projects", poll_interval=0.02, settle_seconds=0.05, max_settle_seconds=2.0)


class _FailsOnce:
    def __init__(self) -> None:
        self.events: list = []
        self.lock = threading.Lock()

    def record(self, event) -> None:
        with self.lock:
            self.events.append(event)
            if len(self.events) == 1:
                raise RuntimeError("database is busy")


def test_a_callback_that_raises_once_gets_the_same_change_set_again(env) -> None:
    root, registry = env
    callback = _FailsOnce()
    handle = registry.register("w", _folder(), on_change=callback.record)
    registry.start_all()
    assert _wait(lambda: handle.warm)
    (root / "projects" / "a.json").write_text("1")
    assert _wait(lambda: handle.delivery.failures == 1)
    assert handle.last_error == "RuntimeError: database is busy"
    assert _wait(lambda: len(callback.events) == 2)
    first, second = callback.events
    assert second.changes == first.changes
    assert second.id == first.id
    assert _wait(lambda: handle.last_error is None)
    assert set(handle.files) == {"a.json"}
    time.sleep(0.3)
    assert len(callback.events) == 2


def test_an_async_callback_that_raises_is_logged_and_tried_again(env, caplog) -> None:
    root, registry = env
    events: list = []

    async def record(event) -> None:
        await asyncio.sleep(0)
        events.append(event)
        if len(events) == 1:
            raise RuntimeError("lease lost")

    handle = registry.register("w", _folder(), on_change=record)
    registry.start_all()
    assert _wait(lambda: handle.warm)
    with caplog.at_level(logging.ERROR):
        (root / "projects" / "a.json").write_text("1")
        assert _wait(lambda: len(events) == 2)
    assert "lease lost" in caplog.text
    assert events[1].changes == events[0].changes
    assert _wait(lambda: handle.last_error is None)


# File watchers


def test_refresh_reads_only_and_poll_delivers(tmp_path: Path) -> None:
    path = tmp_path / "cfg.json"
    path.write_text('{"n": 1}')
    events: list = []
    handle = WatcherHandle(path, on_change=events.append, name="cfg")
    handle.refresh()
    path.write_text('{"n": 22}')
    handle.refresh()
    assert events == []
    handle.poll()
    assert [event.snapshot.current for event in events] == [{"n": 22}]
    assert events[0].previous.current == {"n": 1}


def test_a_file_callback_that_raises_once_gets_the_same_change_again(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setattr(delivery, "RETRY_INITIAL_SECONDS", 0.05)
    path = tmp_path / "cfg.json"
    path.write_text('{"n": 1}')
    callback = _FailsOnce()
    handle = WatcherHandle(path, on_change=callback.record, name="cfg")
    handle.refresh()
    path.write_text('{"n": 22}')
    handle.poll()
    assert handle.last_error == "RuntimeError: database is busy"
    assert handle.delivery.failures == 1
    handle.poll()
    assert len(callback.events) == 1  # backoff
    time.sleep(0.06)
    handle.poll()
    first, second = callback.events
    assert second.id == first.id and second.attempt == 2
    assert second.previous.current == {"n": 1}
    assert second.snapshot.current == {"n": 22}
    assert handle.last_error is None
    handle.poll()
    assert len(callback.events) == 2


def test_a_file_watcher_thread_retries_an_async_callback(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(delivery, "RETRY_INITIAL_SECONDS", 0.05)
    path = tmp_path / "cfg.json"
    path.write_text('{"n": 1}')
    events: list = []

    async def record(event) -> None:
        events.append(event)
        if len(events) == 1:
            raise RuntimeError("busy")

    handle = WatcherHandle(path, poll_interval=0.02, on_change=record, name="cfg")
    handle.start()
    try:
        path.write_text('{"n": 22}')
        assert _wait(lambda: len(events) == 2)
        assert events[1].id == events[0].id
        assert _wait(lambda: handle.last_error is None)
    finally:
        handle.stop()


def test_acknowledge_skips_a_pending_file_change(tmp_path: Path) -> None:
    path = tmp_path / "cfg.json"
    path.write_text('{"n": 1}')
    calls: list = []

    def boom(event) -> None:
        calls.append(event)
        raise RuntimeError("boom")

    handle = WatcherHandle(path, on_change=boom, name="cfg")
    handle.refresh()
    path.write_text('{"n": 22}')
    handle.poll()
    handle.acknowledge()
    assert handle.last_error is None
    assert handle.delivery.failures == 0
    handle.poll()
    assert len(calls) == 1
