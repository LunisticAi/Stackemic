"""Password hashing and verification utilities."""

from __future__ import annotations

import base64
import hmac
import re
import secrets
from typing import Any

_bcrypt: Any = None
_BCRYPT_IMPORT_ERROR: Exception | None = None

try:
    import bcrypt as _bcrypt
except Exception as exc:  # pragma: no cover - exercised through _require_bcrypt
    _BCRYPT_IMPORT_ERROR = exc


BCRYPT_ROUNDS = 12
MAX_PASSWORD_BYTES = 72
API_KEY_PREFIX = "sk"
API_KEY_LOCATOR_BYTES = 8
API_KEY_SECRET_BYTES = 32
_API_KEY_PATTERN = re.compile(r"^sk_([0-9a-f]{16})_([A-Za-z0-9_-]{32,})$")


def _require_bcrypt() -> Any:
    if _bcrypt is None:
        raise RuntimeError(
            "bcrypt is required for password hashing. Install stackemic."
        ) from _BCRYPT_IMPORT_ERROR
    return _bcrypt


def hash_password(password: str) -> str:
    """Hash a password using bcrypt.

    bcrypt reads at most 72 bytes of input. A longer password raises
    ``ValueError`` so that it is never stored in a truncated form.
    """
    encoded = password.encode("utf-8")
    if len(encoded) > MAX_PASSWORD_BYTES:
        raise ValueError(f"password must not be longer than {MAX_PASSWORD_BYTES} bytes")
    bcrypt_module = _require_bcrypt()
    return str(
        bcrypt_module.hashpw(
            encoded,
            bcrypt_module.gensalt(rounds=BCRYPT_ROUNDS),
        ).decode("utf-8")
    )


def _bcrypt_cost(hashed_password: str) -> int | None:
    raw = str(hashed_password or "").strip()
    if not raw.startswith("$2"):
        return None
    parts = raw.split("$")
    if len(parts) < 4:
        return None
    try:
        return int(parts[2])
    except ValueError:
        return None


def verify_password(plain_password: str, hashed_password: str) -> bool:
    """Verify a password against its hash.

    A password longer than 72 bytes never matches, because ``hash_password``
    never stores one.
    """
    raw = str(hashed_password or "").strip()
    if not raw.startswith("$2"):
        return False
    encoded = plain_password.encode("utf-8")
    if len(encoded) > MAX_PASSWORD_BYTES:
        return False
    bcrypt_module = _require_bcrypt()
    try:
        return bool(
            bcrypt_module.checkpw(
                encoded,
                raw.encode("utf-8"),
            )
        )
    except ValueError:
        return False


def needs_rehash(hashed_password: str) -> bool:
    """Check if a password hash needs to be upgraded."""
    _require_bcrypt()
    cost = _bcrypt_cost(hashed_password)
    if cost is None:
        return True
    return cost != BCRYPT_ROUNDS


def token_version_of(user: Any) -> int:
    """Return the ``token_version`` of ``user``; a user model without the field has version 0."""

    return int(getattr(user, "token_version", 0))


def generate_secret_key(length: int = 32) -> str:
    """Generate a cryptographically secure secret key."""
    return secrets.token_urlsafe(length)


def generate_api_key() -> str:
    """Generate an API key with an indexed public locator and private secret."""
    locator = secrets.token_hex(API_KEY_LOCATOR_BYTES)
    secret = secrets.token_urlsafe(API_KEY_SECRET_BYTES)
    return f"{API_KEY_PREFIX}_{locator}_{secret}"


def api_key_locator(raw_key: str) -> str:
    """Extract the fixed-size public locator from a canonical API key."""
    token = str(raw_key or "").strip()
    match = _API_KEY_PATTERN.fullmatch(token)
    if match is None:
        raise ValueError("malformed API key")
    return match.group(1)


def _b64encode(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).decode("ascii").rstrip("=")


def _b64decode(value: str) -> bytes:
    raw = str(value or "").strip()
    if not raw:
        raise ValueError("invalid base64 payload")
    padding = "=" * (-len(raw) % 4)
    return base64.urlsafe_b64decode(raw + padding)


def hash_api_key(raw_key: str) -> str:
    token = str(raw_key or "").strip()
    if not token:
        raise ValueError("raw_key must not be empty")
    salt = secrets.token_bytes(16)
    import hashlib

    digest = hmac.new(salt, token.encode("utf-8"), hashlib.sha256).digest()
    return f"v1${_b64encode(salt)}${_b64encode(digest)}"


def verify_api_key(raw_key: str, stored_hash: str) -> bool:
    token = str(raw_key or "").strip()
    encoded = str(stored_hash or "").strip()
    if not token or not encoded:
        return False

    try:
        version, salt_b64, digest_b64 = encoded.split("$", 2)
    except ValueError:
        return False
    if version != "v1":
        return False

    try:
        salt = _b64decode(salt_b64)
        expected = _b64decode(digest_b64)
    except Exception:
        return False

    import hashlib

    candidate = hmac.new(salt, token.encode("utf-8"), hashlib.sha256).digest()
    return hmac.compare_digest(candidate, expected)


def constant_time_compare(a: str, b: str) -> bool:
    """Compare two strings in constant time to prevent timing attacks."""
    return hmac.compare_digest(a.encode("utf-8"), b.encode("utf-8"))


__all__ = [
    "MAX_PASSWORD_BYTES",
    "hash_password",
    "verify_password",
    "needs_rehash",
    "generate_secret_key",
    "generate_api_key",
    "api_key_locator",
    "hash_api_key",
    "verify_api_key",
    "constant_time_compare",
    "token_version_of",
]
