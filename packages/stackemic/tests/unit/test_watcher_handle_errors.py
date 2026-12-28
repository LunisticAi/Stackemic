from __future__ import annotations

import os
import time
from pathlib import Path

import pytest
from stackemic.runtime.serve.live.watchers import WatcherHandle, WatcherRegistry, WatcherSnapshot


def _handle(path: Path) -> WatcherHandle:
    return WatcherHandle(path, poll_interval=0.05, name="cfg")


def test_invalid_utf8_sets_last_error_and_keeps_current(tmp_path: Path) -> None:
    path = tmp_path / "cfg.json"
    path.write_text('{"a": 1}', "utf-8")
    handle = _handle(path)
    first = handle.refresh()
    path.write_bytes(b"\xff\xfe\x00")
    second = handle.refresh()
    assert "utf-8" in (second.last_error or "").lower()
    assert second.current == {"a": 1}
    assert second.version == first.version + 1


def test_folder_in_place_of_file_sets_last_error(tmp_path: Path) -> None:
    path = tmp_path / "cfg.json"
    path.write_text("{}", "utf-8")
    handle = _handle(path)
    handle.refresh()
    path.unlink()
    path.mkdir()
    snapshot = handle.refresh()
    assert snapshot.last_error is not None


@pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0, reason="root ignores modes")
def test_permission_error_sets_last_error(tmp_path: Path) -> None:
    path = tmp_path / "cfg.json"
    path.write_text("{}", "utf-8")
    handle = _handle(path)
    handle.refresh()
    path.write_text('{"b": 2}', "utf-8")
    path.chmod(0)
    try:
        snapshot = handle.refresh()
    finally:
        path.chmod(0o600)
    assert snapshot.last_error is not None
    assert snapshot.current == {}


def test_same_mtime_different_size_is_a_change(tmp_path: Path) -> None:
    path = tmp_path / "cfg.txt"
    path.write_text("a", "utf-8")
    stamp = time.time_ns()
    os.utime(path, ns=(stamp, stamp))
    handle = _handle(path)
    first = handle.refresh()
    path.write_text("abc", "utf-8")
    os.utime(path, ns=(stamp, stamp))
    second = handle.refresh()
    assert second.version == first.version + 1
    assert second.current == "abc"


def test_registry_rejects_a_folder_for_a_file_watcher(tmp_path: Path) -> None:
    registry = WatcherRegistry()
    with pytest.raises(ValueError, match=str(tmp_path)):
        registry.register("x", tmp_path)
    assert registry.get("x") is None


def test_start_with_unreadable_file_runs_a_thread(tmp_path: Path) -> None:
    path = tmp_path / "cfg.json"
    path.write_bytes(b"\xff\xfe\x00")
    handle = _handle(path)
    try:
        handle.start()
        assert handle.running is True
        assert handle._thread is not None and handle._thread.is_alive()
    finally:
        handle.stop()


def _wait(predicate, timeout: float = 3.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return predicate()


def test_poll_loop_survives_a_refresh_exception(tmp_path: Path, monkeypatch) -> None:
    path = tmp_path / "cfg.json"
    path.write_text("{}", "utf-8")
    events: list[object] = []
    handle = WatcherHandle(path, poll_interval=0.05, name="cfg", on_change=events.append)
    original = WatcherSnapshot.from_path.__func__
    calls = {"n": 0}

    def flaky(cls, p, previous=None):
        calls["n"] += 1
        if calls["n"] == 2:
            raise RuntimeError("boom")
        return original(cls, p, previous)

    monkeypatch.setattr(WatcherSnapshot, "from_path", classmethod(flaky))
    try:
        handle.start()
        time.sleep(0.3)
        assert handle._thread is not None and handle._thread.is_alive()
        path.write_text('{"a": 1}', "utf-8")
        assert _wait(lambda: len(events) == 1)
    finally:
        handle.stop()


def test_fix_after_error_gives_a_change_event(tmp_path: Path) -> None:
    path = tmp_path / "cfg.json"
    path.write_bytes(b"\xff\xfe\x00")
    events: list[object] = []
    handle = WatcherHandle(path, poll_interval=0.05, name="cfg", on_change=events.append)
    try:
        handle.start()
        path.write_text('{"ok": true}', "utf-8")
        assert _wait(lambda: len(events) == 1)
        assert events[0].snapshot.current == {"ok": True}
    finally:
        handle.stop()


def test_start_all_starts_every_handle_when_one_fails_refresh(tmp_path: Path, monkeypatch) -> None:
    good = tmp_path / "good.json"
    good.write_text("{}", "utf-8")
    bad = tmp_path / "bad.json"
    bad.write_text("{}", "utf-8")
    registry = WatcherRegistry()
    registry.register("bad", bad, poll_interval=0.05)
    registry.register("good", good, poll_interval=0.05)
    original = WatcherSnapshot.from_path.__func__

    def flaky(cls, p, previous=None):
        if Path(p) == bad:
            raise RuntimeError("boom")
        return original(cls, p, previous)

    monkeypatch.setattr(WatcherSnapshot, "from_path", classmethod(flaky))
    try:
        registry.start_all()
        assert registry.get("good").running is True
        assert registry.get("bad").running is True
        assert registry.get("bad")._thread.is_alive()
    finally:
        registry.stop_all()
