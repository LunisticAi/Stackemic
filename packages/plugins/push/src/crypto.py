"""RFC 8291 message encryption (aes128gcm, RFC 8188 with one record) and VAPID tokens (RFC 8292)."""

from __future__ import annotations

import base64
import json
import os
from typing import Any

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

RECORD_SIZE = 4096
KEY_ID_LENGTH = 65
HEADER_LENGTH = 16 + 4 + 1 + KEY_ID_LENGTH
TAG_AND_DELIMITER = 17
KEY_INFO = b"WebPush: info\x00"
CEK_INFO = b"Content-Encoding: aes128gcm\x00"
NONCE_INFO = b"Content-Encoding: nonce\x00"


def b64url(data: bytes) -> str:
    """Base64url without padding."""

    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def unb64url(text: str) -> bytes:
    """Decode base64url text with or without padding."""

    try:
        return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    except (ValueError, TypeError) as error:
        raise ValueError("not base64url text") from error


def _public_point(key: ec.EllipticCurvePublicKey) -> bytes:
    return bytes(
        key.public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    )


def _load_public(p256dh: str) -> tuple[ec.EllipticCurvePublicKey, bytes]:
    raw = unb64url(p256dh)
    if len(raw) != KEY_ID_LENGTH or raw[0] != 0x04:
        raise ValueError("p256dh must be an uncompressed P-256 point of 65 bytes")
    try:
        return ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), raw), raw
    except ValueError as error:
        raise ValueError("p256dh is not a point on the P-256 curve") from error


def validate_keys(p256dh: str, auth: str) -> None:
    """Refuse a receiver key or auth secret of the wrong shape; the error names the field."""

    try:
        _load_public(p256dh)
    except ValueError as error:
        raise ValueError(f"p256dh: {error}") from error
    try:
        secret = unb64url(auth)
    except ValueError as error:
        raise ValueError("auth: not base64url text") from error
    if len(secret) != 16:
        raise ValueError("auth must have 16 bytes")


def _derive(
    shared: bytes, auth_secret: bytes, receiver: bytes, sender: bytes, salt: bytes
) -> tuple[bytes, bytes]:
    key_info = KEY_INFO + receiver + sender
    ikm = HKDF(hashes.SHA256(), 32, salt=auth_secret, info=key_info).derive(shared)
    cek = HKDF(hashes.SHA256(), 16, salt=salt, info=CEK_INFO).derive(ikm)
    nonce = HKDF(hashes.SHA256(), 12, salt=salt, info=NONCE_INFO).derive(ikm)
    return cek, nonce


def encrypt_record(
    plaintext: bytes,
    p256dh: str,
    auth: str,
    *,
    salt: bytes | None = None,
    sender_private: ec.EllipticCurvePrivateKey | None = None,
    record_size: int = RECORD_SIZE,
) -> bytes:
    """Encrypt ``plaintext`` for one receiver as one aes128gcm record (RFC 8291 section 3.4)."""

    if len(plaintext) + TAG_AND_DELIMITER > record_size:
        raise ValueError("plaintext does not fit into one record")
    receiver_key, receiver = _load_public(p256dh)
    auth_secret = unb64url(auth)
    if len(auth_secret) != 16:
        raise ValueError("auth must have 16 bytes")
    salt = os.urandom(16) if salt is None else salt
    if len(salt) != 16:
        raise ValueError("salt must have 16 bytes")
    sender_private = sender_private or ec.generate_private_key(ec.SECP256R1())
    sender = _public_point(sender_private.public_key())
    shared = sender_private.exchange(ec.ECDH(), receiver_key)
    cek, nonce = _derive(shared, auth_secret, receiver, sender, salt)
    ciphertext = bytes(AESGCM(cek).encrypt(nonce, plaintext + b"\x02", None))
    return salt + record_size.to_bytes(4, "big") + bytes([KEY_ID_LENGTH]) + sender + ciphertext


def decrypt_record(record: bytes, receiver_private: ec.EllipticCurvePrivateKey, auth: str) -> bytes:
    """Decrypt one aes128gcm record; ``ValueError`` when it is short, forged or malformed."""

    if len(record) < HEADER_LENGTH + TAG_AND_DELIMITER:
        raise ValueError("record is too short")
    salt = record[:16]
    key_id_length = record[20]
    if key_id_length != KEY_ID_LENGTH:
        raise ValueError("record key identifier is not a P-256 point")
    sender = record[21 : 21 + KEY_ID_LENGTH]
    ciphertext = record[HEADER_LENGTH:]
    try:
        sender_key = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), sender)
    except ValueError as error:
        raise ValueError("record sender key is not valid") from error
    auth_secret = unb64url(auth)
    receiver = _public_point(receiver_private.public_key())
    shared = receiver_private.exchange(ec.ECDH(), sender_key)
    cek, nonce = _derive(shared, auth_secret, receiver, sender, salt)
    try:
        padded = AESGCM(cek).decrypt(nonce, ciphertext, None)
    except InvalidTag as error:
        raise ValueError("record authentication failed") from error
    body = padded.rstrip(b"\x00")
    if not body.endswith(b"\x02"):
        raise ValueError("record has no final delimiter")
    return bytes(body[:-1])


def plaintext_envelope(kind: str, tag: str, payload: Any) -> bytes:
    """The plaintext of a message: ``{"v": 1, "kind", "tag", "data", "data_b64"}`` as sorted JSON."""

    if kind not in ("notify", "clear"):
        raise ValueError("kind must be notify or clear")
    data: Any = None
    data_b64: str | None = None
    if isinstance(payload, (bytes, bytearray)):
        data_b64 = b64url(bytes(payload))
    elif payload is not None:
        data = payload
    envelope = {"v": 1, "kind": kind, "tag": tag, "data": data, "data_b64": data_b64}
    return json.dumps(envelope, separators=(",", ":"), sort_keys=True).encode()


def platform_message(record: bytes) -> dict[str, Any]:
    """The JSON value that APNs and FCM carry: ``{"v": 1, "c": <base64url record>}``."""

    return {"v": 1, "c": b64url(record)}


def generate_vapid() -> tuple[str, str]:
    """A new VAPID pair: the public point and the private scalar, both base64url."""

    key = ec.generate_private_key(ec.SECP256R1())
    scalar = key.private_numbers().private_value.to_bytes(32, "big")
    return b64url(_public_point(key.public_key())), b64url(scalar)


def vapid_jwt(private_scalar: str, audience: str, subject: str, expires_at: int) -> str:
    """An ES256 VAPID token (RFC 8292) with the claims ``aud``, ``exp`` and ``sub``."""

    key = ec.derive_private_key(int.from_bytes(unb64url(private_scalar), "big"), ec.SECP256R1())
    header = b64url(json.dumps({"typ": "JWT", "alg": "ES256"}, separators=(",", ":")).encode())
    claims = b64url(
        json.dumps(
            {"aud": audience, "exp": expires_at, "sub": subject}, separators=(",", ":")
        ).encode()
    )
    signing_input = f"{header}.{claims}".encode()
    r, s = decode_dss_signature(key.sign(signing_input, ec.ECDSA(hashes.SHA256())))
    return f"{header}.{claims}.{b64url(r.to_bytes(32, 'big') + s.to_bytes(32, 'big'))}"


def private_key_from(scalar: str) -> ec.EllipticCurvePrivateKey:
    """The P-256 private key of a base64url scalar."""

    return ec.derive_private_key(int.from_bytes(unb64url(scalar), "big"), ec.SECP256R1())
