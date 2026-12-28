from __future__ import annotations

import hashlib
from dataclasses import FrozenInstanceError

import pytest
from stackemic.mesh import (
    BlobIntegrityError,
    BlobNotFoundError,
    BlobRef,
    BlobRefType,
    BlobTooLargeError,
    NetworkError,
    NetworkTransactionError,
)
from stackemic.mesh.blobs import (
    parse_blob_ref,
    piece_bytes,
    piece_count,
    piece_range,
    valid_sha256,
)

EMPTY = hashlib.sha256(b"").hexdigest()


def test_blob_ref_accepts_the_digest_of_empty_bytes():
    ref = BlobRef(EMPTY, 0)
    assert ref.sha256 == EMPTY
    assert ref.size == 0


@pytest.mark.parametrize(
    "sha256",
    [EMPTY.upper(), EMPTY[:63], EMPTY + "0", None, 5, b"0" * 64, EMPTY + "\n"],
)
def test_blob_ref_refuses_a_malformed_digest(sha256):
    with pytest.raises(ValueError, match="sha256"):
        BlobRef(sha256, 0)  # type: ignore[arg-type]


@pytest.mark.parametrize("size", [-1, True, 1.0, "1", None])
def test_blob_ref_refuses_a_malformed_size(size):
    with pytest.raises(ValueError, match="size"):
        BlobRef(EMPTY, size)  # type: ignore[arg-type]


def test_blob_ref_is_frozen():
    ref = BlobRef(EMPTY, 0)
    with pytest.raises(FrozenInstanceError):
        ref.size = 1  # type: ignore[misc]


def test_valid_sha256():
    assert valid_sha256(EMPTY)
    assert not valid_sha256(None)
    assert not valid_sha256(EMPTY + "\n")
    assert not valid_sha256(EMPTY.upper())


@pytest.mark.parametrize(
    ("error", "code"),
    [
        (BlobNotFoundError, "blob_not_found"),
        (BlobIntegrityError, "blob_integrity_failed"),
        (BlobTooLargeError, "blob_too_large"),
        (NetworkTransactionError, "network_transaction_open"),
    ],
)
def test_blob_errors_have_stable_codes(error, code):
    assert error.code == code
    assert issubclass(error, NetworkError)


def test_network_transaction_error_is_a_runtime_error():
    assert issubclass(NetworkTransactionError, RuntimeError)


def test_blob_too_large_is_a_value_error():
    assert issubclass(BlobTooLargeError, ValueError)


@pytest.mark.parametrize("limit", [65_536, 4 * 1024 * 1024, 67_108_864])
def test_a_full_chunk_fits_a_message_of_the_given_limit(limit):
    import base64

    from stackemic.runtime.network.blobs.service import READ_ENVELOPE_BYTES, chunk_bytes

    assert len(base64.b64encode(bytes(chunk_bytes(limit)))) + READ_ENVELOPE_BYTES <= limit
    assert chunk_bytes(65_536) == 46_080


def test_the_envelope_budget_covers_the_largest_tenant():
    from stackemic.mesh.certificates import canonical_bytes
    from stackemic.runtime.network.blobs.service import READ_ENVELOPE_BYTES

    answer = {
        "v": 1,
        "id": "0" * 36,
        "ok": True,
        "body": {"size": 2**40, "tenant": "\U0001f600" * 256, "data": ""},
    }
    assert len(canonical_bytes(answer)) <= READ_ENVELOPE_BYTES


def test_blob_ref_type_round_trips_a_ref_and_none():
    column = BlobRefType()
    ref = BlobRef(EMPTY, 7)
    stored = column.process_bind_param(ref, None)
    assert stored == f"{EMPTY}:7"
    assert column.process_result_value(stored, None) == ref
    assert column.process_bind_param(None, None) is None
    assert column.process_result_value(None, None) is None
    assert column.python_type is BlobRef


def test_blob_ref_type_refuses_a_value_that_is_not_a_ref():
    with pytest.raises(TypeError):
        BlobRefType().process_bind_param(f"{EMPTY}:7", None)


@pytest.mark.parametrize("text", ["", "abc", f"{EMPTY}", f"{EMPTY}:x", f"{EMPTY}:-1", "bad:3"])
def test_a_malformed_stored_value_raises_value_error(text):
    with pytest.raises(ValueError):
        BlobRefType().process_result_value(text, None)
    with pytest.raises(ValueError):
        parse_blob_ref(text)


MIB = 1_048_576
GIB = 1024 * MIB


@pytest.mark.parametrize(
    ("size", "step", "count"),
    [
        (0, MIB, 0),
        (GIB, MIB, 1024),
        (10 * GIB, 16 * MIB, 640),
        (1024 * GIB, GIB, 1024),
        (MIB + 1, MIB, 2),
    ],
)
def test_the_piece_layout_depends_only_on_the_size(size, step, count):
    assert piece_bytes(size) == step
    assert piece_count(size) == count


def test_piece_range_gives_the_offset_and_length_of_a_piece():
    assert piece_range(MIB + 1, 0) == (0, MIB)
    assert piece_range(MIB + 1, 1) == (MIB, 1)
