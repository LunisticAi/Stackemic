"""Origin signatures of replicated changes."""

from __future__ import annotations

import base64
import binascii
from typing import Any, Mapping

from stackemic.mesh import identity
from stackemic.mesh.certificates import canonical_bytes
from stackemic.mesh.errors import MembershipError

SIGNED_FIELDS = (
    "origin_node",
    "origin_seq",
    "hlc",
    "tenant",
    "table_name",
    "primary_key",
    "op",
    "columns",
    "schema_fingerprint",
)


def change_message(change: Mapping[str, Any]) -> bytes:
    """Canonical bytes that the origin node signs for ``change``, column values included."""

    return canonical_bytes({field: change[field] for field in SIGNED_FIELDS})


def sign_change(seed: bytes, change: Mapping[str, Any]) -> str:
    """Return the base64 signature of ``change`` made with the node ``seed``."""

    return base64.b64encode(identity.sign(seed, change_message(change))).decode("ascii")


def verify_change(change: Mapping[str, Any]) -> bool:
    """Whether ``change`` carries a valid signature of its ``origin_node`` (the node ID is its key)."""

    try:
        signature = base64.b64decode(change["signature"], validate=True)
        identity.verify(change["origin_node"], change_message(change), signature)
    except (KeyError, TypeError, ValueError, binascii.Error, MembershipError):
        return False
    return True


def seal(seed: bytes, unsigned: Mapping[str, Any]) -> dict[str, Any]:
    """``unsigned`` plus its change signature (used by tests and tools).

    The result carries ``txn``, the transaction ID, as a pull answer does; it defaults to the
    sequence of the change (a transaction of one change). It is not signed.
    """

    return {
        "txn": unsigned["origin_seq"],
        **unsigned,
        "signature": sign_change(seed, unsigned),
    }


__all__ = ["SIGNED_FIELDS", "change_message", "seal", "sign_change", "verify_change"]
