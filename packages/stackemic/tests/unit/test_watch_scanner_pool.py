from __future__ import annotations

import threading
import time
from pathlib import Path

import pytest
from stackemic.core.models.watch_targets import Folder
from stackemic.files import disk
from stackemic.runtime.serve.live.folders import FolderSubscription, ScanKey
from stackemic.runtime.serve.live.scanning import ScannerPool


def _folder(path: str = "", **kwargs) -> Folder:
    return Folder(path, poll_interval=0.03, settle_seconds=0.05, max_settle_seconds=1.0, **kwargs)


def _sub(root: Path, name: str, path: str = "", *, target: str | None = None, **kwargs):
    folder = _folder(path, **kwargs)
    parts = tuple(path.split("/")) if path else ()
    tenant = kwargs.get("tenant")
    if isinstance(tenant, str):
        parts = ("_tenants", tenant, *parts)
    return FolderSubscription(
        name=name,
        folder=folder,
        key=ScanKey(root, parts, recursive=folder.recursive),
        display=path or ".",
        target=target,
    )


class _Sink:
    def __init__(self) -> None:
        self.events: list[tuple[str, tuple[str, ...]]] = []

    def __call__(self, subscription, event) -> None:
        self.events.append((subscription.name, tuple(change.path for change in event.changes)))


def _wait(predicate, timeout: float = 3.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


@pytest.fixture
def pool():
    created = ScannerPool()
    yield created
    for scanner in created.scanners:
        scanner.stop()


def test_two_subscriptions_on_one_folder_share_one_scanner_and_thread(tmp_path, pool) -> None:
    (tmp_path / "p").mkdir()
    before = threading.active_count()
    sink = _Sink()
    pool.attach(_sub(tmp_path, "a", "p"), sink)
    pool.attach(_sub(tmp_path, "b", "p"), sink)
    assert len(pool.scanners) == 1
    assert threading.active_count() - before == 1


def test_a_child_subscription_attaches_to_the_parent_scanner(tmp_path, pool) -> None:
    (tmp_path / "p" / "c").mkdir(parents=True)
    sink = _Sink()
    pool.attach(_sub(tmp_path, "parent", "p"), sink)
    pool.attach(_sub(tmp_path, "child", "p/c"), sink)
    assert len(pool.scanners) == 1
    time.sleep(0.15)
    (tmp_path / "p" / "c" / "a.json").write_text("x")
    assert _wait(lambda: ("child", ("a.json",)) in sink.events)
    assert _wait(lambda: ("parent", ("c/a.json",)) in sink.events)


def test_a_parent_subscription_absorbs_a_child_scanner(tmp_path, pool) -> None:
    (tmp_path / "p" / "c").mkdir(parents=True)
    sink = _Sink()
    child = _sub(tmp_path, "child", "p/c")
    pool.attach(child, sink)
    old_thread = pool.scanners[0].thread
    time.sleep(0.15)
    pool.attach(_sub(tmp_path, "parent", "p"), sink)
    assert len(pool.scanners) == 1
    assert _wait(lambda: not old_thread.is_alive())
    assert sink.events == []
    time.sleep(0.15)
    (tmp_path / "p" / "c" / "a.json").write_text("x")
    assert _wait(lambda: ("child", ("a.json",)) in sink.events)
    assert [name for name, _ in sink.events].count("child") == 1


def test_detach_of_the_last_subscription_stops_the_thread(tmp_path, pool) -> None:
    (tmp_path / "p").mkdir()
    sub = _sub(tmp_path, "a", "p")
    pool.attach(sub, _Sink())
    thread = pool.scanners[0].thread
    pool.detach(sub)
    assert pool.scanners == ()
    assert _wait(lambda: not thread.is_alive())


def test_a_tenant_subscription_does_not_nest_below_a_location_root_scan(tmp_path, pool) -> None:
    (tmp_path / "_tenants" / "t1" / "p").mkdir(parents=True)
    sink = _Sink()
    pool.attach(_sub(tmp_path, "root", ""), sink)
    pool.attach(_sub(tmp_path, "tenant", "p", tenant="t1"), sink)
    assert len(pool.scanners) == 2


def test_two_hundred_files_use_one_thread(tmp_path, pool) -> None:
    (tmp_path / "p").mkdir()
    for index in range(200):
        (tmp_path / "p" / f"f{index}.json").write_text("x")
    before = threading.active_count()
    pool.attach(_sub(tmp_path, "a", "p"), _Sink())
    assert threading.active_count() - before == 1


def test_each_changed_file_is_hashed_once_for_two_subscriptions(
    tmp_path, pool, monkeypatch
) -> None:
    (tmp_path / "p").mkdir()
    calls: list[tuple[str, ...]] = []
    real = disk.digest

    def counting(root, parts):
        calls.append(parts)
        return real(root, parts)

    monkeypatch.setattr(disk, "digest", counting)
    (tmp_path / "p" / "a.json").write_text("x")
    sink = _Sink()
    pool.attach(_sub(tmp_path, "a", "p"), sink)
    pool.attach(_sub(tmp_path, "b", "p"), sink)
    time.sleep(0.2)
    assert calls.count(("p", "a.json")) == 1


def test_a_scanner_error_sets_last_error_and_the_thread_survives(
    tmp_path, pool, monkeypatch
) -> None:
    (tmp_path / "p").mkdir()
    sub = _sub(tmp_path, "a", "p")
    pool.attach(sub, _Sink())
    time.sleep(0.1)

    def boom(*_args, **_kwargs):
        raise PermissionError("denied")

    monkeypatch.setattr(disk, "scan", boom)
    assert _wait(lambda: "PermissionError" in (sub.last_error or ""))
    assert pool.scanners[0].thread.is_alive()


@pytest.mark.parametrize("direct_first", [True, False])
@pytest.mark.parametrize("direct_path", ["p", "p/c"])
@pytest.mark.parametrize("recursive_path", ["p", "p/c"])
def test_direct_and_recursive_watchers_each_get_their_own_files(
    tmp_path, pool, direct_first, direct_path, recursive_path
) -> None:
    (tmp_path / "p" / "c" / "d").mkdir(parents=True)
    sink = _Sink()
    subs = [
        _sub(tmp_path, "direct", direct_path, recursive=False),
        _sub(tmp_path, "recursive", recursive_path),
    ]
    for sub in subs if direct_first else reversed(subs):
        pool.attach(sub, sink)
    assert len(pool.scanners) == 2
    assert _wait(lambda: all(sub.warm for sub in subs))
    written = ("p/a.json", "p/c/b.json", "p/c/d/e.json")
    for path in written:
        (tmp_path / path).write_text("x")

    def below(folder: str) -> set[str]:
        return {path[len(folder) + 1 :] for path in written if path.startswith(f"{folder}/")}

    expected = {
        "direct": {path for path in below(direct_path) if "/" not in path},
        "recursive": below(recursive_path),
    }

    def seen(name: str) -> set[str]:
        return {path for who, paths in list(sink.events) if who == name for path in paths}

    assert _wait(lambda: all(seen(name) == paths for name, paths in expected.items()))
    time.sleep(0.15)
    assert {name: seen(name) for name in expected} == expected


def test_equal_direct_watchers_share_one_scanner(tmp_path, pool) -> None:
    (tmp_path / "p").mkdir()
    pool.attach(_sub(tmp_path, "a", "p", recursive=False), _Sink())
    pool.attach(_sub(tmp_path, "b", "p", recursive=False), _Sink())
    assert len(pool.scanners) == 1


def test_a_direct_watcher_never_serves_a_direct_watcher_below_it(tmp_path, pool) -> None:
    (tmp_path / "p" / "c").mkdir(parents=True)
    sink = _Sink()
    child = _sub(tmp_path, "child", "p/c", recursive=False)
    pool.attach(_sub(tmp_path, "parent", "p", recursive=False), sink)
    pool.attach(child, sink)
    assert len(pool.scanners) == 2
    assert _wait(lambda: child.warm)
    (tmp_path / "p" / "c" / "a.json").write_text("x")
    assert _wait(lambda: ("child", ("a.json",)) in sink.events)
    assert [name for name, _ in sink.events] == ["child"]


def test_a_large_recursive_tree_does_not_put_a_direct_watcher_over_its_limit(
    tmp_path, pool
) -> None:
    (tmp_path / "p" / "c").mkdir(parents=True)
    for index in range(5):
        (tmp_path / "p" / "c" / f"{index}.json").write_text("x")
    direct = _sub(tmp_path, "direct", "p", recursive=False, max_entries=2)
    large = _sub(tmp_path, "large", "p", max_entries=2)
    pool.attach(large, _Sink())
    pool.attach(direct, _Sink())
    assert _wait(lambda: large.last_error is not None and direct.warm)
    assert direct.last_error is None
