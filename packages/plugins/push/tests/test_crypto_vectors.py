"""Encryption vectors shared with the TypeScript client."""

from __future__ import annotations

import json
from importlib import resources

import pytest
from stackemic.plugins.push import crypto

VECTORS = json.loads(
    (resources.files("stackemic.plugins.push") / "vectors/push-vectors.json").read_text()
)
VALID = [*VECTORS["rfc8291"], *VECTORS["envelope"]]


@pytest.mark.parametrize("vector", VALID, ids=lambda vector: vector["id"])
def test_a_vector_encrypts_and_decrypts(vector) -> None:
    record = crypto.encrypt_record(
        crypto.unb64url(vector["plaintext"]),
        vector["receiver_public"],
        vector["auth"],
        salt=crypto.unb64url(vector["salt"]),
        sender_private=crypto.private_key_from(vector["sender_private"]),
        record_size=vector["record_size"],
    )
    assert crypto.b64url(record) == vector["record"]
    receiver = crypto.private_key_from(vector["receiver_private"])
    assert crypto.decrypt_record(record, receiver, vector["auth"]) == crypto.unb64url(
        vector["plaintext"]
    )


@pytest.mark.parametrize("vector", VECTORS["envelope"], ids=lambda vector: vector["id"])
def test_an_envelope_vector_has_the_platform_message(vector) -> None:
    record = crypto.unb64url(vector["record"])
    assert crypto.platform_message(record) == vector["message"]
    plaintext = crypto.unb64url(vector["plaintext"])
    assert json.loads(plaintext) == vector["plaintext_json"]


@pytest.mark.parametrize("vector", VECTORS["invalid"], ids=lambda vector: vector["id"])
def test_an_invalid_vector_is_refused(vector) -> None:
    receiver = crypto.private_key_from(vector["receiver_private"])
    with pytest.raises(ValueError):
        crypto.decrypt_record(crypto.unb64url(vector["record"]), receiver, vector["auth"])


def test_validate_keys_refuses_bad_shapes() -> None:
    good = VECTORS["rfc8291"][0]
    crypto.validate_keys(good["receiver_public"], good["auth"])
    compressed = crypto.b64url(b"\x02" + b"\x01" * 32)
    with pytest.raises(ValueError, match="p256dh"):
        crypto.validate_keys(compressed, good["auth"])
    with pytest.raises(ValueError, match="auth"):
        crypto.validate_keys(good["receiver_public"], crypto.b64url(b"\x00" * 15))


def test_a_plaintext_over_the_record_size_is_refused() -> None:
    good = VECTORS["rfc8291"][0]
    with pytest.raises(ValueError, match="fit"):
        crypto.encrypt_record(b"x" * 4080, good["receiver_public"], good["auth"])
    crypto.encrypt_record(b"x" * 4079, good["receiver_public"], good["auth"])


def test_the_plaintext_envelope_places_json_and_bytes() -> None:
    assert json.loads(crypto.plaintext_envelope("notify", "t", {"a": 1}))["data"] == {"a": 1}
    assert json.loads(crypto.plaintext_envelope("notify", "t", b"\x01"))["data_b64"] == "AQ"
    cleared = json.loads(crypto.plaintext_envelope("clear", "t", None))
    assert cleared["data"] is None and cleared["data_b64"] is None
    with pytest.raises(ValueError):
        crypto.plaintext_envelope("other", "t", None)
