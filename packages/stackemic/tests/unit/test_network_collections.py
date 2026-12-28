from __future__ import annotations

import hashlib
import json

import pytest
from stackemic.mesh import BlobCollection, BlobRef, CollectionEntry
from stackemic.mesh.collections import (
    COLLECTION_FORMAT,
    MAX_COLLECTION_BYTES,
    decode_collection,
    encode_collection,
    validate_entry_path,
)


def ref_of(data: bytes) -> BlobRef:
    return BlobRef(hashlib.sha256(data).hexdigest(), len(data))


def sample() -> BlobCollection:
    return BlobCollection(
        (
            CollectionEntry("a/b.txt", ref_of(b"b")),
            CollectionEntry("empty/dir", None),
            CollectionEntry("run.sh", ref_of(b"#!"), executable=True),
        )
    )


def test_a_collection_round_trips_canonically():
    collection = sample()
    data = encode_collection(collection)
    assert decode_collection(data) == collection
    assert encode_collection(decode_collection(data)) == data
    value = json.loads(data)
    assert value["format"] == COLLECTION_FORMAT
    assert value["entries"][1] == {"path": "empty/dir", "directory": True}
    assert value["entries"][2]["executable"] is True
    assert " " not in data.decode()


@pytest.mark.parametrize(
    "path", ["/a", "a/../b", "a//b", "./a", "a\\b", "a\x00", "", "x" * 1025, "a/", None, 5]
)
def test_paths_must_be_relative_posix_without_dot_segments(path):
    with pytest.raises(ValueError):
        BlobCollection((CollectionEntry(path, ref_of(b"x")),))
    data = json.dumps(
        {"format": COLLECTION_FORMAT, "entries": [{"path": path, **_file_fields()}]}
    ).encode()
    with pytest.raises(ValueError):
        decode_collection(data)


@pytest.mark.parametrize("path", ["C:x", "a/C:x"])
def test_a_path_with_a_drive_is_refused(path):
    with pytest.raises(ValueError, match="without ':'"):
        validate_entry_path(path)
    with pytest.raises(ValueError):
        BlobCollection((CollectionEntry(path, ref_of(b"x")),))


def _file_fields() -> dict:
    ref = ref_of(b"x")
    return {"sha256": ref.sha256, "size": ref.size, "executable": False}


def test_a_path_of_1024_characters_is_accepted():
    path = "/".join(["x" * 100] * 9 + ["x" * 115])
    assert len(path) == 1024
    assert BlobCollection((CollectionEntry(path, ref_of(b"x")),)).entries[0].path == path


def test_entries_must_be_sorted_and_unique():
    first, second = CollectionEntry("a", ref_of(b"a")), CollectionEntry("b", ref_of(b"b"))
    with pytest.raises(ValueError, match="sorted"):
        BlobCollection((second, first))
    with pytest.raises(ValueError, match="unique"):
        BlobCollection((first, first))


def test_a_directory_entry_cannot_have_files_below_it():
    with pytest.raises(ValueError, match="has files below"):
        BlobCollection((CollectionEntry("a", None), CollectionEntry("a/b", ref_of(b"b"))))
    with pytest.raises(ValueError, match="also a directory"):
        BlobCollection((CollectionEntry("a", ref_of(b"a")), CollectionEntry("a/b", ref_of(b"b"))))
    with pytest.raises(ValueError, match="also a directory"):
        BlobCollection((CollectionEntry("a", ref_of(b"a")), CollectionEntry("a/b", None)))
    nested = BlobCollection((CollectionEntry("a", None), CollectionEntry("a/b", None)))
    assert len(nested.entries) == 2


@pytest.mark.parametrize(
    "data",
    [
        b"not json",
        b"\xff\xfe",
        b"[]",
        json.dumps({"format": "other", "entries": []}).encode(),
        json.dumps({"format": COLLECTION_FORMAT}).encode(),
        json.dumps({"format": COLLECTION_FORMAT, "entries": ["x"]}).encode(),
        json.dumps(
            {
                "format": COLLECTION_FORMAT,
                "entries": [{"path": "a", **_file_fields(), "executable": 1}],
            }
        ).encode(),
        json.dumps(
            {"format": COLLECTION_FORMAT, "entries": [{"path": "a", "sha256": "no", "size": 1}]}
        ).encode(),
    ],
)
def test_a_non_manifest_blob_is_refused(data):
    with pytest.raises(ValueError):
        decode_collection(data)


def test_a_manifest_above_16_mib_is_refused():
    with pytest.raises(ValueError, match="16 MiB"):
        decode_collection(b" " * (MAX_COLLECTION_BYTES + 1))
    entries = tuple(
        CollectionEntry(f"{index:06d}/" + "x" * 900, ref_of(b"x")) for index in range(20_000)
    )
    with pytest.raises(ValueError, match="16 MiB"):
        encode_collection(BlobCollection(entries))
