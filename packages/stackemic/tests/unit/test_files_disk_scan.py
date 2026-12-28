from __future__ import annotations

import os
from pathlib import Path

import pytest
from stackemic.files import disk
from stackemic.files.api import FilesAPI
from stackemic.files.config import Files
from stackemic.files.errors import FilePathError


def test_missing_folder_is_missing_not_empty(tmp_path: Path) -> None:
    result = disk.scan(tmp_path, ("nope",), limit=10)
    assert result.missing is True and result.files == {}


def test_empty_folder_is_not_missing(tmp_path: Path) -> None:
    (tmp_path / "a").mkdir()
    result = disk.scan(tmp_path, ("a",), limit=10)
    assert result.missing is False and result.files == {}


def test_nested_files_carry_stats_and_dirs_are_listed(tmp_path: Path) -> None:
    (tmp_path / "p" / "x" / "y").mkdir(parents=True)
    (tmp_path / "p" / "x" / "y" / "a.json").write_text("abc")
    (tmp_path / "p" / "b.png").write_bytes(b"\x89PNG\x00\xff")
    result = disk.scan(tmp_path, ("p",), limit=10)
    assert set(result.files) == {("x", "y", "a.json"), ("b.png",)}
    mtime_ns, size = result.files[("x", "y", "a.json")]
    assert size == 3 and mtime_ns > 0
    assert result.dirs == {("x",), ("x", "y")}


def test_staging_and_dotfiles_are_skipped(tmp_path: Path) -> None:
    (tmp_path / "p").mkdir()
    (tmp_path / "p" / ".a.json.stage-0123abcd").write_text("x")
    (tmp_path / "p" / ".hidden").write_text("x")
    (tmp_path / "p" / "a.json").write_text("x")
    assert set(disk.scan(tmp_path, ("p",), limit=10).files) == {("a.json",)}


def test_reserved_first_segments_are_skipped_at_the_root_only(tmp_path: Path) -> None:
    (tmp_path / "_tenants" / "t1").mkdir(parents=True)
    (tmp_path / "_tenants" / "t1" / "a.json").write_text("x")
    (tmp_path / "_stackemic").mkdir()
    (tmp_path / "_stackemic" / "z").write_text("x")
    (tmp_path / "b.json").write_text("x")
    assert set(disk.scan(tmp_path, (), limit=10).files) == {("b.json",)}
    assert set(disk.scan(tmp_path, ("_tenants", "t1"), limit=10).files) == {("a.json",)}


@pytest.mark.skipif(os.name != "posix", reason="symlinks")
def test_links_are_never_reported(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("s")
    (tmp_path / "p").mkdir()
    (tmp_path / "p" / "link").symlink_to(outside, target_is_directory=True)
    (tmp_path / "p" / "flink").symlink_to(outside / "secret.txt")
    (tmp_path / "p" / "real.txt").write_text("r")
    result = disk.scan(tmp_path, ("p",), limit=10)
    assert set(result.files) == {("real.txt",)}
    assert result.dirs == frozenset()


def test_limit_stops_the_scan(tmp_path: Path) -> None:
    (tmp_path / "p").mkdir()
    for index in range(5):
        (tmp_path / "p" / f"f{index}").write_text("x")
    result = disk.scan(tmp_path, ("p",), limit=3)
    assert result.over_limit is True
    assert len(result.files) == 3


def _api(tmp_path: Path) -> FilesAPI:
    return FilesAPI(Files(), {"project": tmp_path})


def test_watch_root_without_tenant(tmp_path: Path) -> None:
    assert _api(tmp_path).watch_root("project", "projects/a", None) == (
        tmp_path,
        ("projects", "a"),
    )


def test_watch_root_with_tenant_and_empty_path(tmp_path: Path) -> None:
    api = _api(tmp_path)
    assert api.watch_root("project", "projects/a", "t1")[1] == ("_tenants", "t1", "projects", "a")
    assert api.watch_root("project", "", None)[1] == ()


def test_watch_root_rejects_escapes(tmp_path: Path) -> None:
    with pytest.raises(FilePathError):
        _api(tmp_path).watch_root("project", "..", None)


@pytest.fixture(params=["secure", "checked"])
def listed_folders(request, monkeypatch) -> list:
    """Run a test on one scan path; the list holds each folder that the scan opened."""
    if request.param == "checked":
        monkeypatch.setattr(disk, "_supports_secure_directory_operations", lambda: False)
    elif not disk._supports_secure_directory_operations():
        pytest.skip("This platform has no secure directory operations.")
    listed: list = []
    real = os.scandir

    def counting(path):
        listed.append(path)
        return real(path)

    monkeypatch.setattr(disk.os, "scandir", counting)
    return listed


def _nested_tree(root: Path) -> None:
    (root / "a.txt").write_text("a")
    (root / "sub" / "deep").mkdir(parents=True)
    for index in range(3):
        (root / "sub" / f"{index}.txt").write_text("x")


def test_a_direct_scan_lists_one_folder_and_never_opens_a_subfolder(
    tmp_path: Path, listed_folders: list
) -> None:
    _nested_tree(tmp_path)
    result = disk.scan(tmp_path, (), limit=100, recursive=False)
    assert set(result.files) == {("a.txt",)}
    assert result.dirs == frozenset()
    assert len(listed_folders) == 1


def test_a_recursive_scan_lists_every_folder(tmp_path: Path, listed_folders: list) -> None:
    _nested_tree(tmp_path)
    result = disk.scan(tmp_path, (), limit=100, recursive=True)
    assert len(result.files) == 4
    assert result.dirs == {("sub",), ("sub", "deep")}
    assert len(listed_folders) == 3


def test_the_limit_of_a_direct_scan_counts_direct_files_only(
    tmp_path: Path, listed_folders: list
) -> None:
    _nested_tree(tmp_path)
    assert not disk.scan(tmp_path, (), limit=1, recursive=False).over_limit
    (tmp_path / "b.txt").write_text("b")
    assert disk.scan(tmp_path, (), limit=1, recursive=False).over_limit
