from __future__ import annotations

import threading
import time
from pathlib import Path

import pytest
from stackemic.core.models.watch_targets import Folder
from stackemic.files import disk
from stackemic.runtime.serve.live.folders import FolderHandle, ScanKey
from stackemic.runtime.serve.live.scanning import ScannerPool
from stackemic.runtime.serve.live.watchers import WatcherRegistry


def _folder(path: str = "projects", **kwargs) -> Folder:
    options = {"poll_interval": 0.03, "settle_seconds": 0.1, "max_settle_seconds": 2.0}
    options.update(kwargs)
    return Folder(path, **options)


class _Recorder:
    def __init__(self) -> None:
        self.events: list = []
        self.threads: set[str] = set()

    def __call__(self, event) -> None:
        self.threads.add(threading.current_thread().name)
        self.events.append(event)


def _wait(predicate, timeout: float = 4.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


@pytest.fixture
def env(tmp_path: Path):
    pool = ScannerPool()
    registry = WatcherRegistry(pool=pool)
    registry.set_folder_resolver(
        lambda folder: ScanKey(tmp_path, tuple(folder.path.split("/")) if folder.path else ())
    )
    yield tmp_path, registry, pool
    registry.stop_all()
    for scanner in pool.scanners:
        scanner.stop()


def _start(registry: WatcherRegistry, tmp_path: Path, name: str, folder: Folder, **kwargs):
    recorder = _Recorder()
    handle = registry.register(name, folder, on_change=recorder, **kwargs)
    registry.start_all()
    assert _wait(lambda: handle.warm)
    return handle, recorder


def test_add_modify_delete_each_give_one_callback(env) -> None:
    root, registry, _ = env
    (root / "projects").mkdir()
    _, recorder = _start(registry, root, "w", _folder())
    target = root / "projects" / "a.json"
    target.write_text("1")
    assert _wait(lambda: len(recorder.events) == 1)
    assert [(c.path, c.kind) for c in recorder.events[0].changes] == [("a.json", "added")]
    target.write_text("22")
    assert _wait(lambda: len(recorder.events) == 2)
    assert recorder.events[1].changes[0].kind == "modified"
    target.unlink()
    assert _wait(lambda: len(recorder.events) == 3)
    assert recorder.events[2].changes[0].kind == "deleted"


def test_ten_writes_give_one_event_and_callbacks_run_on_the_delivery_thread(env) -> None:
    root, registry, _ = env
    (root / "projects").mkdir()
    _, recorder = _start(registry, root, "w", _folder(settle_seconds=0.3))
    for index in range(10):
        (root / "projects" / f"f{index}.json").write_text("x")
    assert _wait(lambda: len(recorder.events) >= 1)
    time.sleep(0.5)
    assert len(recorder.events) == 1
    assert len(recorder.events[0].changes) == 10
    assert recorder.threads == {"stackemic-watch-delivery"}


def test_an_atomic_write_gives_one_change_and_no_staging_name(env) -> None:
    root, registry, _ = env
    (root / "projects").mkdir()
    _, recorder = _start(registry, root, "w", _folder())
    disk.write_atomic(root, ("projects", "a.json"), b"{}")
    assert _wait(lambda: len(recorder.events) == 1)
    time.sleep(0.3)
    assert [c.path for c in recorder.events[0].changes] == ["a.json"]
    assert len(recorder.events) == 1


def test_include_exclude_and_outside_symlink(env) -> None:
    root, registry, _ = env
    (root / "projects").mkdir()
    outside = root.parent / f"{root.name}-outside"
    outside.mkdir()
    (outside / "x.json").write_text("x")
    (root / "projects" / "link").symlink_to(outside, target_is_directory=True)
    _, recorder = _start(registry, root, "w", _folder(include=("**/*.json",), exclude=("tmp/**",)))
    (root / "projects" / "tmp").mkdir()
    (root / "projects" / "tmp" / "a.json").write_text("x")
    (root / "projects" / "b.md").write_text("x")
    (root / "projects" / "c.json").write_text("x")
    assert _wait(lambda: len(recorder.events) == 1)
    time.sleep(0.3)
    assert [c.path for c in recorder.events[0].changes] == ["c.json"]
    assert len(recorder.events) == 1


def test_removing_and_recreating_the_folder(env) -> None:
    root, registry, _ = env
    (root / "projects").mkdir()
    (root / "projects" / "a.json").write_text("x")
    handle, recorder = _start(registry, root, "w", _folder())
    (root / "projects" / "a.json").unlink()
    (root / "projects").rmdir()
    assert _wait(lambda: handle.last_error is not None)
    assert "does not exist" in handle.last_error
    (root / "projects").mkdir()
    (root / "projects" / "a.json").write_text("x")
    assert _wait(lambda: handle.last_error is None)
    time.sleep(0.4)
    assert recorder.events == []


def test_too_many_entries_sets_last_error(env) -> None:
    root, registry, _ = env
    (root / "projects").mkdir()
    handle, _ = _start(registry, root, "w", _folder(max_entries=2))
    for index in range(4):
        (root / "projects" / f"f{index}").write_text("x")
    assert _wait(lambda: "more than 2" in (handle.last_error or ""))


def test_sync_registers_rebinds_and_removes_folder_watchers(env) -> None:
    root, registry, _ = env
    (root / "projects" / "p1").mkdir(parents=True)
    (root / "projects" / "p2").mkdir(parents=True)
    first = _Recorder()
    synced = registry.sync(
        "mirror",
        {"p1": _folder("projects/p1"), "p2": _folder("projects/p2")},
        callbacks={"p1": first, "p2": first},
    )
    assert set(synced) == {"p1", "p2"}
    registry.start_all()
    second = _Recorder()
    again = registry.sync("mirror", {"p1": _folder("projects/p1")}, callbacks={"p1": second})
    assert again["p1"] is synced["p1"]
    assert registry.get("root/mirror:p2") is None
    time.sleep(0.2)
    (root / "projects" / "p1" / "a.json").write_text("x")
    assert _wait(lambda: len(second.events) == 1)
    assert first.events == []


def test_two_hundred_files_use_one_scanner_thread(env) -> None:
    root, registry, pool = env
    (root / "projects").mkdir()
    for index in range(200):
        (root / "projects" / f"f{index}.json").write_text("x")
    _start(registry, root, "w", _folder())
    assert len(pool.scanners) == 1


def test_binary_files_are_hashed_not_read(env) -> None:
    root, registry, _ = env
    (root / "projects").mkdir()
    _, recorder = _start(registry, root, "w", _folder())
    (root / "projects" / "a.png").write_bytes(b"\x89PNG\x00\xff\xfe")
    assert _wait(lambda: len(recorder.events) == 1)
    change = recorder.events[0].changes[0]
    assert change.size == 7 and len(change.sha256) == 64


def test_identical_registration_shares_one_handle(env, caplog) -> None:
    root, registry, _ = env
    (root / "projects").mkdir()
    one = registry.register("one", _folder(), target_id="M.m")
    with caplog.at_level("WARNING"):
        two = registry.register("two", _folder(), target_id="M.m")
    assert one is two and isinstance(one, FolderHandle)
    assert sum("overlap (duplicate)" in record.message for record in caplog.records) == 1
    registry.start_all()
    assert one.running
    registry.unregister("one")
    assert one.running
    registry.unregister("two")
    assert not one.running


def test_a_folder_given_to_a_file_name_and_a_file_to_a_folder_handle_are_distinct(env) -> None:
    root, registry, _ = env
    (root / "projects").mkdir()
    (root / "a.json").write_text("{}")
    registry.register("file", "a.json", base_path=root)
    registry.register("folder", _folder())
    assert registry.get("file") is not registry.get("folder")
    with pytest.raises(TypeError):
        registry.refresh("folder")


def _sync_handles(registry: WatcherRegistry):
    from stackemic.core.context.endpoint import WatcherHandles

    return WatcherHandles({}, registry=registry, bind_callback=lambda **_kwargs: _Recorder())


def _import_edits(self) -> None: ...


def _import_other(self) -> None: ...


def test_dynamic_sync_shares_identical_subscriptions_and_warns_once(env, caplog) -> None:
    root, registry, _ = env
    (root / "projects").mkdir()
    handles = _sync_handles(registry)
    with caplog.at_level("WARNING"):
        one = handles.sync("a", {"p": _folder()}, call=_import_edits, payload={"id": "p"})["p"]
        two = handles.sync("b", {"p": _folder()}, call=_import_edits, payload={"id": "p"})["p"]
    assert one is two
    assert sum("overlap (duplicate)" in record.message for record in caplog.records) == 1
    handles.sync("b", {}, call=_import_edits)
    assert one.owners == {"root/a:p"}


def test_dynamic_sync_with_another_payload_or_call_keeps_separate_subscriptions(
    env, caplog
) -> None:
    root, registry, _ = env
    (root / "projects").mkdir()
    handles = _sync_handles(registry)
    with caplog.at_level("WARNING"):
        one = handles.sync("a", {"p": _folder()}, call=_import_edits, payload={"id": "1"})["p"]
        two = handles.sync("b", {"p": _folder()}, call=_import_edits, payload={"id": "2"})["p"]
        three = handles.sync("c", {"p": _folder()}, call=_import_other, payload={"id": "1"})["p"]
    assert len({id(one), id(two), id(three)}) == 3
    assert not [record for record in caplog.records if "overlap" in record.message]


def test_dynamic_sync_warns_once_about_double_delivery(env, caplog) -> None:
    root, registry, _ = env
    (root / "projects" / "a").mkdir(parents=True)
    handles = _sync_handles(registry)
    with caplog.at_level("WARNING"):
        handles.sync("a", {"p": _folder("projects")}, call=_import_edits, payload={"id": "p"})
        handles.sync("b", {"p": _folder("projects/a")}, call=_import_edits, payload={"id": "p"})
        handles.sync("b", {"p": _folder("projects/a")}, call=_import_edits, payload={"id": "p"})
    messages = [record.message for record in caplog.records]
    assert sum("overlap (double_delivery)" in message for message in messages) == 1


def test_a_removed_duplicate_is_no_longer_reported(env) -> None:
    root, registry, _ = env
    (root / "projects").mkdir()
    registry.register("one", _folder(overlap="error"), target_id="M.m")
    with pytest.raises(Exception):
        registry.register("two", _folder(overlap="error"), target_id="M.m")
        registry.report_overlaps(boot=False)
    registry.unregister("two")
    assert registry.overlaps() == ()
    registry.report_overlaps(boot=False)


def test_a_direct_folder_watcher_reports_add_change_and_delete_of_direct_files(env) -> None:
    root, registry, _ = env
    (root / "projects" / "sub").mkdir(parents=True)
    handle, recorder = _start(registry, root, "w", _folder(recursive=False))
    assert _wait(lambda: handle.warm)
    target = root / "projects" / "a.txt"
    for index, (kind, change) in enumerate(
        (
            ("added", lambda: target.write_text("1")),
            ("modified", lambda: target.write_text("two")),
            ("deleted", target.unlink),
        )
    ):
        (root / "projects" / "sub" / f"{kind}.txt").write_text("x")
        change()
        assert _wait(lambda count=index + 1: len(recorder.events) == count)
        assert [(c.path, c.kind) for c in recorder.events[index].changes] == [("a.txt", kind)]


def _overlap_kinds(registry: WatcherRegistry) -> list[str]:
    return [overlap.kind for overlap in registry.overlaps()]


@pytest.mark.parametrize("direct_first", [True, False])
@pytest.mark.parametrize(
    ("direct", "recursive", "kinds"),
    [
        ("projects", "projects/a", []),
        ("projects", "projects", ["double_delivery"]),
        ("projects/a", "projects", ["double_delivery"]),
    ],
)
def test_overlaps_of_a_direct_and_a_recursive_watcher(
    env, direct, recursive, kinds, direct_first
) -> None:
    _, registry, _ = env
    folders = [_folder(direct, recursive=False), _folder(recursive)]
    for index, folder in enumerate(folders if direct_first else reversed(folders)):
        registry.register(f"w{index}", folder, target_id="M.m")
    assert _overlap_kinds(registry) == kinds


def test_a_file_watcher_overlaps_a_direct_folder_only_for_a_direct_file(env) -> None:
    root, registry, _ = env
    (root / "projects" / "a").mkdir(parents=True)
    registry.register("folder", _folder(recursive=False), target_id="M.m")
    registry.register("deep", "projects/a/x.json", base_path=root, target_id="M.m")
    assert _overlap_kinds(registry) == []
    registry.register("near", "projects/x.json", base_path=root, target_id="M.m")
    assert _overlap_kinds(registry) == ["double_delivery"]
