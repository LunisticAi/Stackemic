from __future__ import annotations

import hashlib
import io
import os

import pytest
from stackemic.files import disk
from stackemic.files.errors import FilePathError


@pytest.fixture(params=["secure", "checked"])
def root(request, tmp_path, monkeypatch):
    if request.param == "checked":
        monkeypatch.setattr(disk, "_supports_secure_directory_operations", lambda: False)
    elif not disk._supports_secure_directory_operations():
        pytest.skip("descriptor-relative operations unavailable")
    return disk.ensure_root(tmp_path / "loc")


def test_ensure_root_creates_private_folder(tmp_path):
    result = disk.ensure_root(tmp_path / "a" / "b")
    assert result.is_dir()
    assert result == type(result)(os.path.realpath(tmp_path / "a" / "b"))


def test_write_then_read(root):
    info = disk.write_atomic(root, ("a", "b", "c.bin"), b"hello")
    assert info.size == 5
    assert info.sha256 == hashlib.sha256(b"hello").hexdigest()
    assert disk.read_bytes(root, ("a", "b", "c.bin")) == b"hello"
    assert disk.digest(root, ("a", "b", "c.bin")).sha256 == info.sha256
    assert disk.stat(root, ("a", "b", "c.bin")).st_size == 5
    assert disk.stat(root, ("nope",)) is None
    assert disk.digest(root, ("nope",)) is None


def test_write_accepts_stream_and_path_and_overwrites(root, tmp_path):
    disk.write_atomic(root, ("s",), io.BytesIO(b"stream"))
    assert disk.read_bytes(root, ("s",)) == b"stream"
    source = tmp_path / "source.bin"
    source.write_bytes(b"from path")
    disk.write_atomic(root, ("s",), source)
    assert disk.read_bytes(root, ("s",)) == b"from path"


def test_read_missing_raises(root):
    with pytest.raises(FileNotFoundError):
        disk.read_bytes(root, ("missing", "x"))


def test_failed_write_leaves_no_stage_file(root, monkeypatch):
    def boom(*args, **kwargs):
        raise OSError("replace failed")

    monkeypatch.setattr(os, "replace", boom)
    with pytest.raises(OSError, match="replace failed"):
        disk.write_atomic(root, ("dir", "f.txt"), b"data")
    assert os.listdir(root / "dir") == []


def test_symlink_below_root_is_refused(root, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret").write_bytes(b"secret")
    os.symlink(outside, root / "link")
    with pytest.raises(FilePathError):
        disk.read_bytes(root, ("link", "secret"))
    with pytest.raises(FilePathError):
        disk.write_atomic(root, ("link", "new"), b"x")
    assert not (outside / "new").exists()
    with pytest.raises(FilePathError):
        disk.stat(root, ("link",))


def test_symlink_file_is_refused(root, tmp_path):
    target = tmp_path / "target"
    target.write_bytes(b"x")
    os.symlink(target, root / "file-link")
    with pytest.raises(FilePathError):
        disk.read_bytes(root, ("file-link",))
    with pytest.raises(FilePathError):
        disk.remove(root, ("file-link",))
    assert target.exists()


def test_case_only_collision_is_refused(root):
    disk.write_atomic(root, ("Report.txt",), b"1")
    with pytest.raises(FilePathError):
        disk.write_atomic(root, ("report.txt",), b"2")
    disk.write_atomic(root, ("Report.txt",), b"3")
    assert disk.read_bytes(root, ("Report.txt",)) == b"3"


def test_remove(root):
    disk.write_atomic(root, ("d", "f"), b"x")
    assert disk.remove(root, ("d", "f")) is True
    assert disk.remove(root, ("d", "f")) is False
    assert disk.remove(root, ("nodir", "f")) is False
    with pytest.raises(FilePathError):
        disk.remove(root, ("d",))


def test_walk_skips_stage_files_and_reserved_folders(root):
    disk.write_atomic(root, ("a.txt",), b"1")
    disk.write_atomic(root, ("sub", "b.txt"), b"2")
    disk.write_atomic(root, ("sub", "deep", "c.txt"), b"3")
    (root / ".a.txt.stage-deadbeef").write_bytes(b"stage")
    (root / "_stackemic").mkdir()
    (root / "_stackemic" / "framework").write_bytes(b"f")
    (root / "_tenants" / "acme").mkdir(parents=True)
    (root / "_tenants" / "acme" / "t.txt").write_bytes(b"t")
    assert disk.walk(root, (), recursive=True) == [
        ("a.txt",),
        ("sub", "b.txt"),
        ("sub", "deep", "c.txt"),
    ]
    assert disk.walk(root, (), recursive=False) == [("a.txt",)]
    assert disk.walk(root, ("sub",), recursive=True) == [("b.txt",), ("deep", "c.txt")]
    assert disk.walk(root, ("_tenants", "acme"), recursive=True) == [("t.txt",)]
    assert disk.walk(root, ("missing",), recursive=True) == []
