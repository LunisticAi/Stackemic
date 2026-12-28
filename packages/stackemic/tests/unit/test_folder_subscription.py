from __future__ import annotations

from pathlib import Path

from stackemic.core.models.watch_targets import Folder
from stackemic.runtime.serve.live.folders import (
    FileChange,
    FileState,
    FolderSubscription,
    ScanKey,
    ScannerState,
    ScanView,
)


def _state(**files: tuple[str, int]) -> dict[str, FileState]:
    return {
        path: FileState(sha256=sha, size=size, mtime_ns=1) for path, (sha, size) in files.items()
    }


def _view(files: dict[str, FileState] | None = None, **kwargs) -> ScanView:
    return ScanView(files or {}, kwargs.pop("missing", False), kwargs.pop("over_limit", False))


def _sub(**folder_kwargs) -> FolderSubscription:
    folder = Folder("p", settle_seconds=1.0, max_settle_seconds=5.0, **folder_kwargs)
    return FolderSubscription(
        name="w", folder=folder, key=ScanKey(Path("/r"), ("p",)), display="project:p"
    )


def test_warm_up_gives_no_event() -> None:
    sub = _sub()
    assert sub.observe(_view(_state(a=("h1", 1))), 0.0) is None
    assert sub.observe(_view(_state(a=("h1", 1))), 10.0) is None


def test_add_modify_delete_in_one_view_give_one_sorted_event() -> None:
    sub = _sub()
    sub.observe(_view(_state(a=("h1", 1), b=("h2", 2))), 0.0)
    view = _view(_state(b=("h2x", 3), c=("h3", 4)))
    assert sub.observe(view, 1.0) is None
    event = sub.observe(view, 2.5)
    assert event is not None
    assert event.changes == (
        FileChange("a", "deleted", None, None),
        FileChange("b", "modified", "h2x", 3),
        FileChange("c", "added", "h3", 4),
    )
    assert set(event.files) == {"b", "c"}
    assert event.attempt == 1
    assert len(event.id) == 32


def test_rename_is_deleted_plus_added() -> None:
    sub = _sub()
    sub.observe(_view(_state(a=("h", 1))), 0.0)
    view = _view(_state(b=("h", 1)))
    sub.observe(view, 1.0)
    event = sub.observe(view, 3.0)
    assert [(c.path, c.kind) for c in event.changes] == [("a", "deleted"), ("b", "added")]


def test_mtime_only_change_is_no_change() -> None:
    sub = _sub()
    sub.observe(_view({"a": FileState("h", 1, 1)}), 0.0)
    assert sub.observe(_view({"a": FileState("h", 1, 99)}), 50.0) is None


def test_changes_inside_the_settle_window_give_one_event() -> None:
    sub = _sub()
    sub.observe(_view(), 0.0)
    files: dict[str, FileState] = {}
    for index in range(10):
        files[f"f{index}"] = FileState(f"h{index}", 1, 1)
        assert sub.observe(_view(dict(files)), 0.1 * index) is None
    event = sub.observe(_view(dict(files)), 2.0)
    assert event is not None and len(event.changes) == 10


def test_continuous_changes_deliver_at_the_maximum_settle_time() -> None:
    sub = _sub()
    sub.observe(_view(), 0.0)
    event = None
    for second in range(1, 20):
        event = sub.observe(_view({"a": FileState(f"h{second}", second, 1)}), float(second) * 0.5)
        if event is not None:
            break
    assert event is not None
    assert sub.observe(_view({"a": FileState("zz", 99, 1)}), 100.0) is None


def test_add_then_delete_inside_the_window_gives_no_event() -> None:
    sub = _sub()
    sub.observe(_view(), 0.0)
    assert sub.observe(_view(_state(a=("h", 1))), 0.2) is None
    assert sub.observe(_view(), 0.4) is None
    assert sub.observe(_view(), 10.0) is None


def test_missing_hold_sets_last_error_and_keeps_the_baseline() -> None:
    sub = _sub()
    sub.observe(_view(_state(a=("h", 1))), 0.0)
    assert sub.observe(_view(missing=True), 1.0) is None
    assert "does not exist" in (sub.last_error or "")
    back = _view(_state(a=("h", 1), b=("h2", 2)))
    sub.observe(back, 2.0)
    event = sub.observe(back, 4.0)
    assert [c.path for c in event.changes] == ["b"]
    assert sub.last_error is None


def test_missing_empty_gives_a_delete_all_event() -> None:
    sub = _sub(missing="empty")
    sub.observe(_view(_state(a=("h", 1), b=("h", 1))), 0.0)
    sub.observe(_view(missing=True), 1.0)
    event = sub.observe(_view(missing=True), 3.0)
    assert [c.kind for c in event.changes] == ["deleted", "deleted"]
    assert sub.last_error is None


def test_over_limit_sets_last_error_and_keeps_the_baseline() -> None:
    sub = _sub()
    sub.observe(_view(_state(a=("h", 1))), 0.0)
    version = sub.version
    assert sub.observe(_view(over_limit=True), 1.0) is None
    assert "more than" in (sub.last_error or "")
    assert sub.version == version + 1
    assert dict(sub.files) == _state(a=("h", 1))


def test_scanner_error_sets_last_error() -> None:
    sub = _sub()
    sub.observe(_view(), 0.0)
    assert sub.observe(ScanView({}, False, False, error="PermissionError: x"), 1.0) is None
    assert sub.last_error == "PermissionError: x"


def _scanner_state(files, key_parts=(), dirs=frozenset(), **kwargs) -> ScannerState:
    return ScannerState(
        key_parts,
        files=files,
        dirs=dirs,
        missing=kwargs.get("missing", False),
        over_limit=kwargs.get("over_limit", False),
        hasher=lambda parts, mtime, size: FileState("/".join(parts), size, mtime),
    )


def test_view_strips_the_prefix_and_applies_include_and_exclude() -> None:
    sub = FolderSubscription(
        name="w",
        folder=Folder("p", include=("**/*.json",), exclude=("tmp/**",)),
        key=ScanKey(Path("/r"), ("p",)),
        display="d",
    )
    state = _scanner_state(
        {
            ("p", "a.json"): (1, 1),
            ("p", "x", "b.json"): (1, 2),
            ("p", "x", "b.md"): (1, 3),
            ("p", "tmp", "c.json"): (1, 4),
            ("q", "d.json"): (1, 5),
        },
        dirs=frozenset({("p",), ("p", "x"), ("p", "tmp"), ("q",)}),
    )
    assert set(sub.view(state).files) == {"a.json", "x/b.json"}


def test_view_reports_a_missing_subfolder_and_the_entry_limit() -> None:
    sub = _sub()
    assert sub.view(_scanner_state({}, dirs=frozenset())).missing is True
    assert sub.view(_scanner_state({}, dirs=frozenset({("p",)}))).missing is False
    small = FolderSubscription(
        name="w",
        folder=Folder("p", max_entries=1),
        key=ScanKey(Path("/r"), ("p",)),
        display="d",
    )
    state = _scanner_state({("p", "a"): (1, 1), ("p", "b"): (1, 1)}, dirs=frozenset({("p",)}))
    assert small.view(state).over_limit is True


def test_a_folder_that_does_not_exist_at_the_start_reports_its_first_files() -> None:
    sub = _sub()
    assert sub.observe(_view(missing=True), 0.0) is None
    assert "does not exist" in (sub.last_error or "")
    assert sub.warm is True
    appeared = _view(_state(a=("h", 1)))
    sub.observe(appeared, 1.0)
    event = sub.observe(appeared, 3.0)
    assert [(c.path, c.kind) for c in event.changes] == [("a", "added")]
