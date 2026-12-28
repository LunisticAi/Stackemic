"""Member records: what one node says about itself, signed by that node.

A member record travels by gossip. A receiver accepts it only after ``verify_record``: the
signature must verify against the node ID, and the certificate in ``info`` must verify and
name the same node. The newest version of a node wins.
"""

from __future__ import annotations

import base64
import binascii
from dataclasses import dataclass
from typing import Any, Mapping

from stackemic.mesh import Certificate, MembershipError, ProtocolError
from stackemic.mesh.certificates import canonical_bytes
from stackemic.mesh.identity import sign, verify

MAX_GOSSIP_RECORDS = 64
MAX_RECORD_BYTES = 32 * 1024
# Gossip needs a few hops to reach every node: liveness allows this many heartbeat windows.
GOSSIP_HOPS = 4


@dataclass(frozen=True)
class MemberRecord:
    """What one node says about itself: signed by that node, newest version wins."""

    node_id: str
    version: int
    info: Mapping[str, Any]
    signature: str


def record_message(node_id: str, version: int, info: Mapping[str, Any]) -> bytes:
    return canonical_bytes({"node": node_id, "version": version, "info": info})


def sign_record(seed: bytes, node_id: str, version: int, info: Mapping[str, Any]) -> MemberRecord:
    signature = sign(seed, record_message(node_id, version, info))
    return MemberRecord(
        node_id=node_id,
        version=version,
        info=dict(info),
        signature=base64.b64encode(signature).decode("ascii"),
    )


def beat_message(node_id: str, beat: int, version: int) -> bytes:
    return canonical_bytes({"node": node_id, "beat": beat, "version": version})


def sign_beat(seed: bytes, node_id: str, beat: int, version: int) -> str:
    return base64.b64encode(sign(seed, beat_message(node_id, beat, version))).decode("ascii")


def verify_beat(node_id: str, beat: int, version: int, signature: str) -> bool:
    """Whether ``signature`` is the signature of ``node_id`` for ``beat`` and ``version``."""

    try:
        raw = base64.b64decode(signature, validate=True)
        verify(node_id, beat_message(node_id, beat, version), raw)
    except (MembershipError, binascii.Error, ValueError, TypeError):
        return False
    return True


def record_to_wire(record: MemberRecord) -> dict[str, Any]:
    return {
        "node": record.node_id,
        "version": record.version,
        "info": dict(record.info),
        "signature": record.signature,
    }


def record_from_wire(value: object) -> MemberRecord:
    malformed = ProtocolError("member record is malformed")
    if not isinstance(value, Mapping):
        raise malformed
    node, version = value.get("node"), value.get("version")
    info, signature = value.get("info"), value.get("signature")
    if not isinstance(node, str) or not isinstance(signature, str):
        raise malformed
    if isinstance(version, bool) or not isinstance(version, int) or version < 1:
        raise malformed
    if not isinstance(info, Mapping):
        raise malformed
    try:
        size = len(canonical_bytes(info))
    except (TypeError, ValueError) as error:
        raise malformed from error
    if size > MAX_RECORD_BYTES:
        raise malformed
    return MemberRecord(node_id=node, version=version, info=dict(info), signature=signature)


def verify_record(record: MemberRecord, runtime: Any) -> Certificate:
    """Check the signature and the certificate of ``record``; return the certificate."""

    try:
        signature = base64.b64decode(record.signature, validate=True)
        verify(
            record.node_id, record_message(record.node_id, record.version, record.info), signature
        )
    except (MembershipError, binascii.Error, ValueError) as error:
        raise ProtocolError("member record signature is not valid") from error
    text = record.info.get("certificate")
    if not isinstance(text, str):
        raise ProtocolError("member record is malformed")
    certificate = Certificate.from_json(text)
    runtime.verify(certificate)
    if certificate.node != record.node_id:
        raise MembershipError("member record certificate does not name the node")
    if record.info.get("application") != certificate.application:
        raise ProtocolError("member record application does not match its certificate")
    return certificate


__all__ = [
    "GOSSIP_HOPS",
    "MAX_GOSSIP_RECORDS",
    "MAX_RECORD_BYTES",
    "MemberRecord",
    "record_from_wire",
    "record_message",
    "record_to_wire",
    "sign_record",
    "sign_beat",
    "verify_beat",
    "verify_record",
]
