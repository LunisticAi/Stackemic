from __future__ import annotations

import json
import threading
import time
from pathlib import Path

import pytest
from stackemic.core.models.watch_targets import watcher_namespace_key
from stackemic.runtime.serve.live.watchers import (
    WatcherEvent,
    WatcherHandle,
    WatcherRegistry,
    WatcherSnapshot,
)


class TestWatcherSnapshot:
    def test_json_file_parses_to_current(self, tmp_path: Path) -> None:
        path = tmp_path / "data.json"
        path.write_text('{"key": "value"}')
        snapshot = WatcherSnapshot.from_path(path)
        assert snapshot.current == {"key": "value"}
        assert snapshot.raw == '{"key": "value"}'
        assert snapshot.last_error is None

    def test_non_json_file_exposes_text(self, tmp_path: Path) -> None:
        path = tmp_path / "data.txt"
        path.write_text("hello world")
        snapshot = WatcherSnapshot.from_path(path)
        assert snapshot.current == "hello world"
        assert snapshot.raw == "hello world"
        assert snapshot.last_error is None

    def test_missing_file_returns_error(self, tmp_path: Path) -> None:
        path = tmp_path / "nonexistent.json"
        snapshot = WatcherSnapshot.from_path(path)
        assert snapshot.last_error is not None
        assert "does not exist" in snapshot.last_error
        assert snapshot.current is None

    def test_invalid_json_preserves_previous_current(self, tmp_path: Path) -> None:
        path = tmp_path / "data.json"
        path.write_text('{"key": "valid"}')
        previous = WatcherSnapshot.from_path(path)
        assert previous.current == {"key": "valid"}

        path.write_text("invalid json")
        snapshot = WatcherSnapshot.from_path(path, previous)
        assert snapshot.current == {"key": "valid"}
        assert snapshot.last_error is not None
        assert snapshot.raw == "invalid json"

    def test_invalid_json_no_previous_returns_none_current(self, tmp_path: Path) -> None:
        path = tmp_path / "data.json"
        path.write_text("invalid json")
        snapshot = WatcherSnapshot.from_path(path)
        assert snapshot.current is None
        assert snapshot.last_error is not None
        assert snapshot.raw == "invalid json"

    def test_valid_json_clears_last_error(self, tmp_path: Path) -> None:
        path = tmp_path / "data.json"
        path.write_text("bad")
        previous = WatcherSnapshot.from_path(path)
        assert previous.current is None
        assert previous.last_error is not None

        path.write_text('{"ok": true}')
        snapshot = WatcherSnapshot.from_path(path, previous)
        assert snapshot.current == {"ok": True}
        assert snapshot.last_error is None
        assert snapshot.mtime > 0

    def test_unchanged_file_keeps_existing_snapshot(self, tmp_path: Path) -> None:
        path = tmp_path / "data.json"
        path.write_text('{"ok": true}')
        previous = WatcherSnapshot.from_path(path)

        snapshot = WatcherSnapshot.from_path(path, previous)

        assert snapshot is previous
        assert snapshot.version == 1


class TestWatcherHandle:
    def test_initial_snapshot_is_none(self, tmp_path: Path) -> None:
        handle = WatcherHandle(tmp_path / "data.json")
        assert handle.snapshot() is None

    def test_refresh_reads_file(self, tmp_path: Path) -> None:
        path = tmp_path / "data.json"
        path.write_text('{"key": "value"}')
        handle = WatcherHandle(path)
        snapshot = handle.refresh()
        assert snapshot.current == {"key": "value"}
        assert handle.snapshot().current == {"key": "value"}

    def test_refresh_preserves_current_on_invalid_json(self, tmp_path: Path) -> None:
        path = tmp_path / "data.json"
        path.write_text('{"key": "original"}')
        handle = WatcherHandle(path)
        snapshot = handle.refresh()
        assert snapshot.current == {"key": "original"}

        path.write_text("broken")
        snapshot = handle.refresh()
        assert snapshot.current == {"key": "original"}
        assert snapshot.last_error is not None

    def test_start_begins_polling(self, tmp_path: Path) -> None:
        path = tmp_path / "data.json"
        path.write_text('{"count": 1}')
        handle = WatcherHandle(path, poll_interval=0.05)
        handle.start()
        assert handle.running is True
        assert handle.snapshot().current == {"count": 1}

        path.write_text('{"count": 2}')
        time.sleep(0.15)
        assert handle.snapshot().current == {"count": 2}
        handle.stop()

    def test_stop_ends_polling(self, tmp_path: Path) -> None:
        path = tmp_path / "data.json"
        path.write_text('{"count": 1}')
        handle = WatcherHandle(path, poll_interval=0.05)
        handle.start()
        assert handle.running is True
        handle.stop()
        assert handle.running is False

    def test_snapshot_is_deterministic(self, tmp_path: Path) -> None:
        path = tmp_path / "data.json"
        path.write_text('{"key": "value"}')
        handle = WatcherHandle(path)
        s1 = handle.refresh()
        s2 = handle.snapshot()
        assert s1 is not None and s2 is not None
        assert s1.current == s2.current

    def test_refresh_from_memory_not_disk(self, tmp_path: Path) -> None:
        path = tmp_path / "data.json"
        path.write_text('{"key": "first"}')
        handle = WatcherHandle(path)
        handle.refresh()
        assert handle.snapshot().current == {"key": "first"}

        handle.snapshot().current["key"] = "mutated"
        assert handle.snapshot().current == {"key": "mutated"}

    def test_on_change_runs_after_initial_refresh_only(self, tmp_path: Path) -> None:
        path = tmp_path / "data.json"
        path.write_text('{"count": 1}')
        events: list[WatcherEvent] = []
        handle = WatcherHandle(path, on_change=events.append, name="config")

        handle.refresh()
        assert events == []

        time.sleep(0.01)
        path.write_text('{"count": 2}')
        handle.refresh()
        assert events == []
        handle.poll()

        assert len(events) == 1
        assert events[0].name == "config"
        assert events[0].snapshot.current == {"count": 2}
        assert events[0].previous.current == {"count": 1}

    def test_invalid_json_does_not_emit_change_until_valid_content(
        self,
        tmp_path: Path,
    ) -> None:
        path = tmp_path / "data.json"
        path.write_text('{"count": 1}')
        events: list[WatcherEvent] = []
        handle = WatcherHandle(path, on_change=events.append, name="config")
        handle.refresh()

        path.write_text("")
        invalid = handle.poll()

        assert invalid.last_error is not None
        assert invalid.current == {"count": 1}
        assert events == []

        path.write_text('{"count": 2}')
        handle.poll()

        assert len(events) == 1
        assert events[0].snapshot.current == {"count": 2}


class TestWatcherRegistry:
    def test_register_creates_handle(self, tmp_path: Path) -> None:
        registry = WatcherRegistry()
        path = tmp_path / "data.json"
        path.write_text("{}")
        handle = registry.register("test", path)
        assert isinstance(handle, WatcherHandle)
        assert registry.get("test") is handle

    def test_unregister_removes_handle(self, tmp_path: Path) -> None:
        registry = WatcherRegistry()
        path = tmp_path / "data.json"
        path.write_text("{}")
        registry.register("test", path)
        registry.unregister("test")
        assert registry.get("test") is None

    def test_snapshot_returns_none_for_missing(self, tmp_path: Path) -> None:
        registry = WatcherRegistry()
        assert registry.snapshot("nonexistent") is None

    def test_start_all_and_stop_all(self, tmp_path: Path) -> None:
        registry = WatcherRegistry()
        p1 = tmp_path / "a.json"
        p2 = tmp_path / "b.json"
        p1.write_text("{}")
        p2.write_text("{}")
        h1 = registry.register("a", p1, poll_interval=0.1)
        h2 = registry.register("b", p2, poll_interval=0.1)
        registry.start_all()
        assert h1.running is True
        assert h2.running is True
        registry.stop_all()
        assert h1.running is False
        assert h2.running is False

    def test_register_auto_starts_after_registry_is_active(self, tmp_path: Path) -> None:
        registry = WatcherRegistry(base_path=tmp_path)
        registry.start_all()
        path = tmp_path / "dynamic.json"
        path.write_text('{"count": 1}')

        handle = registry.register("dynamic", "dynamic.json", poll_interval=0.05)

        assert handle.running is True
        assert handle.current == {"count": 1}
        registry.stop_all()

    def test_sync_namespace_registers_expected_and_removes_stale(self, tmp_path: Path) -> None:
        keep = tmp_path / "keep.json"
        stale = tmp_path / "stale.json"
        keep.write_text('{"keep": true}')
        stale.write_text('{"stale": true}')
        registry = WatcherRegistry(base_path=tmp_path)

        handles = registry.sync(
            "runtime.artifacts",
            {"keep": "keep.json", "stale": "stale.json"},
        )
        registry.poll_all()
        assert set(handles) == {"keep", "stale"}
        assert registry.get(watcher_namespace_key(None, "runtime.artifacts", "keep")).current == {
            "keep": True
        }
        assert registry.get(watcher_namespace_key(None, "runtime.artifacts", "stale")).current == {
            "stale": True
        }

        handles = registry.sync("runtime.artifacts", {"keep": "keep.json"})

        assert set(handles) == {"keep"}
        assert registry.get(watcher_namespace_key(None, "runtime.artifacts", "keep")) is not None
        assert registry.get(watcher_namespace_key(None, "runtime.artifacts", "stale")) is None

    def test_poll_all_updates_all(self, tmp_path: Path) -> None:
        registry = WatcherRegistry()
        p1 = tmp_path / "a.json"
        p2 = tmp_path / "b.json"
        p1.write_text('{"v": 1}')
        p2.write_text('{"v": 2}')
        registry.register("a", p1)
        registry.register("b", p2)
        registry.poll_all()
        assert registry.snapshot("a").current == {"v": 1}
        assert registry.snapshot("b").current == {"v": 2}

    def test_handles_property_returns_copy(self, tmp_path: Path) -> None:
        registry = WatcherRegistry()
        path = tmp_path / "data.json"
        path.write_text("{}")
        registry.register("test", path)
        handles_copy = registry.handles
        handles_copy["other"] = WatcherHandle(tmp_path / "other.json")
        assert "other" not in registry.handles

    def test_thread_safe_concurrent_access(self, tmp_path: Path) -> None:
        registry = WatcherRegistry()
        for i in range(10):
            p = tmp_path / f"{i}.json"
            p.write_text(json.dumps({"i": i}))
            registry.register(str(i), p)

        errors: list[Exception] = []

        def access_registry() -> None:
            try:
                for _ in range(20):
                    for name in list(registry.handles):
                        registry.snapshot(name)
                        registry.poll_all()
            except Exception as e:
                errors.append(e)

        threads = [threading.Thread(target=access_registry) for _ in range(5)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=5)

        assert not errors

    def test_register_uses_registry_base_path_by_default(self, tmp_path: Path) -> None:
        path = tmp_path / "dynamic.json"
        path.write_text('{"enabled": true}')
        registry = WatcherRegistry(base_path=tmp_path)

        handle = registry.register("dynamic", "dynamic.json")
        snapshot = registry.refresh("dynamic")

        assert handle.path == path
        assert snapshot.current == {"enabled": True}

    def test_register_replaces_existing_handle_and_stops_previous(self, tmp_path: Path) -> None:
        first = tmp_path / "first.json"
        second = tmp_path / "second.json"
        first.write_text("{}")
        second.write_text("{}")
        registry = WatcherRegistry(base_path=tmp_path)
        original = registry.register("dynamic", "first.json", poll_interval=0.05)
        original.start()

        replacement = registry.register("dynamic", "second.json")

        assert original.running is False
        assert registry.get("dynamic") is replacement
        assert replacement.path == second

    def test_start_stop_and_refresh_named_handle(self, tmp_path: Path) -> None:
        path = tmp_path / "dynamic.json"
        path.write_text('{"count": 1}')
        registry = WatcherRegistry(base_path=tmp_path)
        registry.register("dynamic", "dynamic.json", poll_interval=0.05)

        handle = registry.start("dynamic")
        assert handle.running is True
        assert handle.current == {"count": 1}

        registry.stop("dynamic")
        assert handle.running is False

        path.write_text('{"count": 2}')
        snapshot = registry.refresh("dynamic")
        assert snapshot.current == {"count": 2}

    def test_named_operations_require_existing_handle(self) -> None:
        registry = WatcherRegistry()

        with pytest.raises(KeyError, match="missing"):
            registry.start("missing")
        with pytest.raises(KeyError, match="missing"):
            registry.stop("missing")
        with pytest.raises(KeyError, match="missing"):
            registry.refresh("missing")
