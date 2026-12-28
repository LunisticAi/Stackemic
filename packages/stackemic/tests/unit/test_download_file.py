from __future__ import annotations

import os
from pathlib import Path
from typing import Optional

import pytest
from stackemic import DownloadFile
from stackemic.core.contracts.download import is_download_file_annotation
from stackemic.storage import DownloadFile as StorageDownloadFile


def test_download_file_is_exported_from_root_and_storage() -> None:
    assert DownloadFile is StorageDownloadFile


def test_from_path_uses_file_name_and_guessed_media_type(tmp_path: Path) -> None:
    source = tmp_path / "clip.mp4"
    source.write_bytes(b"mp4-bytes")

    download = DownloadFile.from_path(source)

    assert download.path == str(source)
    assert download.content is None
    assert download.filename == "clip.mp4"
    assert download.media_type == "video/mp4"
    assert download.inline is False


def test_from_path_accepts_explicit_name_media_type_and_inline(tmp_path: Path) -> None:
    source = tmp_path / "render-42.bin"
    source.write_bytes(b"x")

    download = DownloadFile.from_path(
        source,
        filename="deck.mp4",
        media_type="video/mp4",
        inline=True,
    )

    assert download.filename == "deck.mp4"
    assert download.media_type == "video/mp4"
    assert download.inline is True


def test_from_bytes_requires_filename_and_defaults_unknown_media_type() -> None:
    download = DownloadFile.from_bytes(b"\x00\x01", filename="payload.unknown-extension")

    assert download.content == b"\x00\x01"
    assert download.path is None
    assert download.media_type == "application/octet-stream"


def test_from_bytes_guesses_media_type_from_filename() -> None:
    assert DownloadFile.from_bytes(b"a,b\n", filename="report.csv").media_type == "text/csv"


def test_from_path_rejects_relative_paths() -> None:
    with pytest.raises(ValueError, match="absolute path"):
        DownloadFile.from_path("relative/clip.mp4")


@pytest.mark.parametrize(
    "filename",
    ["", "../clip.mp4", "dir/clip.mp4", "dir\\clip.mp4", "clip\x00.mp4", "clip\n.mp4", "a" * 256],
)
def test_filename_rejects_paths_control_characters_and_oversized_names(filename: str) -> None:
    with pytest.raises(ValueError, match="filename"):
        DownloadFile.from_bytes(b"x", filename=filename)


@pytest.mark.parametrize("media_type", ["", "video", "video/mp4\r\nx-injected: 1", "video/ mp4"])
def test_media_type_rejects_malformed_values(media_type: str) -> None:
    with pytest.raises(ValueError, match="media_type"):
        DownloadFile.from_bytes(b"x", filename="clip.mp4", media_type=media_type)


def test_constructor_requires_exactly_one_source() -> None:
    with pytest.raises(ValueError, match="exactly one"):
        DownloadFile(filename="clip.mp4", media_type="video/mp4")
    with pytest.raises(ValueError, match="exactly one"):
        DownloadFile(
            filename="clip.mp4",
            media_type="video/mp4",
            path="/tmp/clip.mp4",
            content=b"x",
        )


def test_content_must_be_bytes() -> None:
    with pytest.raises(TypeError, match="bytes"):
        DownloadFile.from_bytes("text", filename="note.txt")  # type: ignore[arg-type]


def test_resolve_size_reads_regular_file_and_bytes(tmp_path: Path) -> None:
    source = tmp_path / "clip.mp4"
    source.write_bytes(b"12345")

    assert DownloadFile.from_path(source).resolve_size() == 5
    assert DownloadFile.from_bytes(b"123", filename="a.bin").resolve_size() == 3


def test_resolve_size_rejects_missing_files(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        DownloadFile.from_path(tmp_path / "missing.mp4").resolve_size()


def test_resolve_size_rejects_directories(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        DownloadFile.from_path(tmp_path, filename="dir.bin").resolve_size()


@pytest.mark.skipif(not hasattr(os, "symlink"), reason="symlinks unavailable")
def test_resolve_size_rejects_symlinks(tmp_path: Path) -> None:
    target = tmp_path / "secret.txt"
    target.write_bytes(b"secret")
    link = tmp_path / "clip.mp4"
    link.symlink_to(target)

    with pytest.raises(FileNotFoundError):
        DownloadFile.from_path(link).resolve_size()


def test_is_download_file_annotation_matches_only_the_exact_type() -> None:
    assert is_download_file_annotation(DownloadFile) is True
    assert is_download_file_annotation(Optional[DownloadFile]) is False
    assert is_download_file_annotation(bytes) is False
    assert is_download_file_annotation(None) is False


@pytest.mark.parametrize(
    ("header", "status", "body", "content_range"),
    [
        (None, 200, b"0123456789", None),
        ("bytes=2-5", 206, b"2345", "bytes 2-5/10"),
        ("bytes=8-99", 206, b"89", "bytes 8-9/10"),
        ("bytes=-3", 206, b"789", "bytes 7-9/10"),
        ("bytes=-99", 206, b"0123456789", "bytes 0-9/10"),
        ("BYTES = 0 - 0", 206, b"0", "bytes 0-0/10"),
        ("bytes=10-", 416, b"", "bytes */10"),
        ("bytes=-0", 416, b"", "bytes */10"),
        ("bytes=5-2", 200, b"0123456789", None),
        ("bytes=0-1,3-4", 200, b"0123456789", None),
        ("bytes=-", 200, b"0123456789", None),
        ("lines=0-1", 200, b"0123456789", None),
    ],
)
def test_byte_range_parts_answer_one_range(header, status, body, content_range) -> None:
    from stackemic.adapters.sdk import byte_range_parts

    parts = byte_range_parts(b"0123456789", header)

    assert (parts.status, parts.body) == (status, body)
    assert parts.headers.get("content-range") == content_range
    assert parts.headers["accept-ranges"] == "bytes"


def test_byte_range_parts_refuse_every_range_of_an_empty_body() -> None:
    from stackemic.adapters.sdk import byte_range_parts

    assert byte_range_parts(b"", "bytes=0-").status == 416
    assert byte_range_parts(b"", "bytes=-1").status == 416
    assert byte_range_parts(b"", None).status == 200
