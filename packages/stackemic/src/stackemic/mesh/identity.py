from __future__ import annotations

import os
from pathlib import Path
from typing import TYPE_CHECKING

from stackemic.databases.file_security import validate_private_directory, validate_private_file

from .errors import MembershipError, NetworkConfigError, NetworkError

if TYPE_CHECKING:
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

NODE_KEY_FILE = "node.key"
NETWORK_KEY_FILE = "network.key"
NETWORK_PUBLIC_FILE = "network.pub"
CERTIFICATE_FILE = "certificate.json"
ADMIN_ID_FILE = "admin.id"
NODE_ID_LENGTH = 64
SEED_BYTES = 32


def require_cryptography() -> None:
    try:
        import cryptography  # noqa: F401
    except ImportError as exc:
        raise NetworkConfigError(
            "Install stackemic-core[network] to use the node network (missing cryptography)."
        ) from exc


def ensure_private_dir(path: Path, *, error: type[NetworkError], label: str) -> Path:
    """Create ``path`` with mode 0700 when it is missing, and refuse it unless it is private."""

    path = Path(path)
    try:
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
        validate_private_directory(path)
    except OSError as exc:
        raise error(f"{label} is not private: {exc}") from exc
    return path


def ensure_key_dir(path: Path) -> Path:
    return ensure_private_dir(path, error=MembershipError, label="key directory")


def _check_seed(seed: bytes) -> bytes:
    if len(seed) != SEED_BYTES:
        raise MembershipError("key file must hold exactly 32 bytes")
    return seed


def load_seed(path: Path) -> bytes:
    path = Path(path)
    try:
        validate_private_file(path)
        return _check_seed(path.read_bytes())
    except FileNotFoundError as exc:
        raise MembershipError(f"key file is missing: {path.name}") from exc
    except OSError as exc:
        raise MembershipError(f"key file is not private: {exc}") from exc


def load_or_create_seed(path: Path) -> bytes:
    path = Path(path)
    try:
        descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        return load_seed(path)
    except OSError as exc:
        raise MembershipError(f"key file cannot be created: {exc}") from exc
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(os.urandom(SEED_BYTES))
    except BaseException:
        path.unlink(missing_ok=True)
        raise
    return load_seed(path)


def create_node_key(key_dir: str | os.PathLike[str]) -> str:
    """Create the node key of ``key_dir`` when it is missing, and return its node ID."""

    require_cryptography()
    directory = ensure_key_dir(Path(key_dir))
    return public_id(load_or_create_seed(directory / NODE_KEY_FILE))


def import_node_key(key_dir: str | os.PathLike[str], source: str | os.PathLike[str]) -> str:
    """Store the private key file ``source`` as the node key, and return its node ID."""

    require_cryptography()
    seed = load_seed(Path(source))
    directory = ensure_key_dir(Path(key_dir))
    target = directory / NODE_KEY_FILE
    try:
        descriptor = os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        if load_seed(target) != seed:
            raise MembershipError("key directory already holds a different node key") from None
        return public_id(seed)
    except OSError as exc:
        raise MembershipError(f"key file cannot be created: {exc}") from exc
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(seed)
    except BaseException:
        target.unlink(missing_ok=True)
        raise
    return public_id(seed)


def read_node_id(key_dir: str | os.PathLike[str]) -> str:
    """Return the node ID of the node key in ``key_dir``."""

    require_cryptography()
    return public_id(load_seed(Path(key_dir) / NODE_KEY_FILE))


def _private_key(seed: bytes) -> Ed25519PrivateKey:
    require_cryptography()
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    return Ed25519PrivateKey.from_private_bytes(_check_seed(seed))


def public_id(seed: bytes) -> str:
    require_cryptography()
    from cryptography.hazmat.primitives import serialization

    key = _private_key(seed).public_key()
    public_hex: str = key.public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw
    ).hex()
    return public_hex


def sign(seed: bytes, message: bytes) -> bytes:
    signature: bytes = _private_key(seed).sign(message)
    return signature


def verify(public_hex: str, message: bytes, signature: bytes) -> None:
    require_cryptography()
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    try:
        Ed25519PublicKey.from_public_bytes(bytes.fromhex(public_hex)).verify(signature, message)
    except (InvalidSignature, ValueError) as exc:
        raise MembershipError("signature is invalid") from exc


def valid_node_id(value: object) -> bool:
    """Whether ``value`` is a node ID: 64 lowercase hexadecimal characters."""

    return (
        isinstance(value, str)
        and len(value) == NODE_ID_LENGTH
        and all(char in "0123456789abcdef" for char in value)
    )


def read_private_text(path: Path) -> str:
    path = Path(path)
    try:
        validate_private_file(path)
        return path.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise MembershipError(f"file is missing: {path.name}") from exc
    except OSError as exc:
        raise MembershipError(f"file is not private: {exc}") from exc


__all__ = [
    "ADMIN_ID_FILE",
    "CERTIFICATE_FILE",
    "NETWORK_KEY_FILE",
    "NETWORK_PUBLIC_FILE",
    "NODE_KEY_FILE",
    "create_node_key",
    "ensure_key_dir",
    "ensure_private_dir",
    "import_node_key",
    "load_or_create_seed",
    "load_seed",
    "public_id",
    "read_node_id",
    "read_private_text",
    "require_cryptography",
    "sign",
    "valid_node_id",
    "verify",
]
