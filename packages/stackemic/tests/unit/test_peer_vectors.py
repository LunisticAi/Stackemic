"""The shared vectors of the peer protocol: the Python code proves that the file matches it.

The TypeScript light member reads the same file, so both languages frame, sign and decode the
same bytes. Write the file again with ``STACKEMIC_WRITE_PEER_VECTORS=1`` after a change.
"""

from __future__ import annotations

import base64
import json
import math
import os
from pathlib import Path
from typing import Any
from unittest import mock
from uuid import UUID

import pytest

pytest.importorskip("cryptography")

from stackemic.mesh import framing, protocol
from stackemic.mesh.certificates import (
    Certificate,
    InviteTicket,
    canonical_bytes,
    issue_certificate,
)
from stackemic.mesh.errors import (
    CertificateSupersededError,
    PeerRevokedError,
    PeerUnauthorizedError,
    PeerUnavailableError,
    ProtocolError,
)
from stackemic.mesh.identity import public_id, sign
from stackemic.mesh.transport import MAX_BI_STREAMS, PeerAddress
from stackemic.runtime.network import rpc

VECTORS = Path(__file__).resolve().parent.parent / "fixtures" / "peer-vectors.json"
FIXED_ID = "00000000-0000-0000-0000-000000000001"
NETWORK_SEED = bytes(range(32))
NODE_SEED = bytes(range(32, 64))
TICKET_SECRET = bytes(range(64, 96))
NOW = 1765900000.0005
TTL_SECONDS = 86400.0
ACCENTED = "caf" + chr(0xE9)
EMOJI = chr(0x1F600)


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def _constants() -> dict[str, Any]:
    close_codes = {
        name: getattr(framing, name) for name in dir(framing) if name.startswith("CLOSE_")
    }
    return {
        "peer_alpn": protocol.PEER_ALPN.decode("ascii"),
        "join_alpn": protocol.JOIN_ALPN.decode("ascii"),
        "envelope_version": protocol.ENVELOPE_VERSION,
        "peer_protocols": list(protocol.PEER_PROTOCOLS),
        "hello_timeout_seconds": protocol.HELLO_TIMEOUT_SECONDS,
        "join_timeout_seconds": protocol.JOIN_TIMEOUT_SECONDS,
        "max_head_bytes": framing.MAX_HEAD_BYTES,
        "max_close_bytes": framing.MAX_CLOSE_BYTES,
        "max_close_reason_bytes": framing.MAX_CLOSE_REASON_BYTES,
        "max_concurrent_streams": rpc.MAX_CONCURRENT_STREAMS,
        "max_open_peer_streams": rpc.MAX_OPEN_PEER_STREAMS,
        "max_bi_streams": MAX_BI_STREAMS,
        "frame_kinds": {
            "head": framing.FRAME_HEAD,
            "text": framing.FRAME_TEXT,
            "bytes": framing.FRAME_BYTES,
            "close": framing.FRAME_CLOSE,
        },
        "close_codes": dict(sorted(close_codes.items())),
    }


def _frames() -> list[dict[str, Any]]:
    cases = [
        ("head", framing.FRAME_HEAD, b'{"a":1}'),
        ("text", framing.FRAME_TEXT, "hello ".encode() + ACCENTED.encode()),
        ("bytes", framing.FRAME_BYTES, bytes(range(16))),
        ("bytes_empty", framing.FRAME_BYTES, b""),
        ("close", framing.FRAME_CLOSE, framing.encode_close(framing.CLOSE_NORMAL, "bye")[5:]),
    ]
    return [
        {
            "name": name,
            "kind": kind,
            "payload": _b64(payload),
            "frame": _b64(framing.encode_frame(kind, payload)),
        }
        for name, kind, payload in cases
    ]


def _heads() -> list[dict[str, Any]]:
    values = [
        {"v": 2, "kind": "request", "op": "network.call", "id": FIXED_ID},
        {
            "text": ACCENTED,
            "emoji": EMOJI,
            "quote": 'a"b\\c',
            "control": "line\n\ttab" + chr(1) + chr(0x7F),
        },
        {"b": 1, "a": [True, False, None, -7, 0], "nested": {"z": "", "y": {}}},
    ]
    return [
        {
            "value": value,
            "canonical": _b64(canonical_bytes(value)),
            "head": _b64(framing.encode_head(value)),
        }
        for value in values
    ]


def _requests() -> list[dict[str, Any]]:
    bodies = {
        "network.hello": {
            "purpose": "call",
            "member": "light",
            "protocols": [10],
            "labels": [],
            "stackemic_version": None,
        },
        "network.call": {"route": "route-id", "payload": {"name": ACCENTED}},
    }
    cases = []
    for op, body in bodies.items():
        with mock.patch("uuid.uuid4", return_value=UUID(int=1)):
            request_id, data = protocol.encode_request(op, body, max_bytes=1 << 20)
        cases.append({"op": op, "id": request_id, "body": body, "data": _b64(data)})
    return cases


def _answers() -> dict[str, Any]:
    errors = [
        PeerRevokedError("certificate is revoked"),
        CertificateSupersededError("certificate is superseded"),
        PeerUnauthorizedError("hello is required"),
        PeerUnavailableError("peer is unavailable"),
        ProtocolError("request is malformed"),
    ]
    return {
        "ok": {
            "id": FIXED_ID,
            "body": {"data": {"ok": True}},
            "data": _b64(
                protocol.encode_response(FIXED_ID, {"data": {"ok": True}}, max_bytes=1 << 20)
            ),
        },
        "errors": [
            {
                "id": FIXED_ID,
                "code": error.code,
                "message": str(error),
                "status": rpc._status_for(error),
                "data": _b64(
                    protocol.encode_error(FIXED_ID, error.code, str(error), rpc._status_for(error))
                ),
            }
            for error in errors
        ],
    }


def _stream_heads() -> dict[str, Any]:
    with mock.patch("uuid.uuid4", return_value=UUID(int=1)):
        stream_id, head = protocol.encode_stream_open(
            "stream", {"route": "route-id", "payload": {}}
        )
        service_id, service = protocol.encode_stream_open("service", {"service": "any"})
    return {
        "open": {"id": stream_id, "head": _b64(head)},
        "service": {"id": service_id, "head": _b64(service)},
        "accept": {"id": FIXED_ID, "head": _b64(protocol.encode_stream_accept(FIXED_ID))},
        "refusal": {
            "id": FIXED_ID,
            "code": "peer_unauthorized",
            "message": "a light member opens only route streams",
            "status": 403,
            "head": _b64(
                protocol.encode_stream_refusal(
                    FIXED_ID, "peer_unauthorized", "a light member opens only route streams", 403
                )
            ),
        },
    }


def _certificates() -> dict[str, Any]:
    network = public_id(NETWORK_SEED)
    node = public_id(NODE_SEED)
    with mock.patch("uuid.uuid4", return_value=UUID(int=1)):
        certificate = issue_certificate(
            network_seed=NETWORK_SEED,
            node=node,
            application="app",
            permissions=("runner", "client"),
            tenant=None,
            ttl_seconds=TTL_SECONDS,
            now=NOW,
        )
    outer = json.loads(certificate.to_json())

    def resigned(**changes: Any) -> str:
        body = {**certificate.body(), **changes}
        signature = sign(NETWORK_SEED, canonical_bytes(body))
        return json.dumps({"body": body, "signature": _b64(signature)})

    flipped = bytearray(base64.b64decode(outer["signature"]))
    flipped[0] ^= 1
    return {
        "network": network,
        "node": node,
        "valid": [
            {
                "json": certificate.to_json(),
                "canonical": _b64(canonical_bytes(certificate.body())),
                "issued_at_ms": certificate.issued_at_ms,
                "expires_at_ms": certificate.expires_at_ms,
                "now_ms": certificate.issued_at_ms + 1000,
            }
        ],
        "invalid": [
            {
                "name": "changed signature",
                "json": json.dumps({"body": outer["body"], "signature": _b64(bytes(flipped))}),
                "network": network,
                "reason": "signature",
            },
            {
                "name": "version 3",
                "json": resigned(v=3),
                "network": network,
                "reason": "parse",
            },
            {
                "name": "float timestamp",
                "json": resigned(issued_at_ms=1.5),
                "network": network,
                "reason": "parse",
            },
            {
                "name": "non-ASCII application",
                "json": resigned(application=ACCENTED),
                "network": network,
                "reason": "parse",
            },
            {
                "name": "other network",
                "json": certificate.to_json(),
                "network": public_id(bytes(range(100, 132))),
                "reason": "network",
            },
        ],
    }


def _tickets() -> list[dict[str, Any]]:
    ticket = InviteTicket(
        network=public_id(NETWORK_SEED),
        admin=PeerAddress(
            public_id(NODE_SEED),
            "https://relay.example.test",
            ("192.0.2.1:4000", "[2001:db8::1]:4001"),
        ),
        secret=TICKET_SECRET,
    )
    return [
        {
            "ticket": ticket.encode(),
            "network": ticket.network,
            "admin": ticket.admin.to_dict(),
            "secret": _b64(ticket.secret),
        }
    ]


def _close_texts() -> list[dict[str, Any]]:
    cases = [
        (framing.CLOSE_REVOKED, "revoked"),
        (framing.CLOSE_SUPERSEDED, "superseded"),
        (framing.CLOSE_EXPIRED, "expired"),
        (framing.CLOSE_NORMAL, "left the view"),
        (framing.CLOSE_NORMAL, "x" * 300),
        (framing.CLOSE_TRY_AGAIN, ACCENTED * 100),
    ]
    result = []
    for code, reason in cases:
        text = framing.close_text(code, reason)
        parsed = framing.parse_close_text(text)
        assert parsed is not None
        result.append({"code": code, "reason": reason, "text": text, "parsed": list(parsed)})
    result.append({"code": None, "reason": "no code", "text": "no code", "parsed": None})
    return result


def build_peer_vectors() -> dict[str, Any]:
    assert math.ceil(NOW * 1000) == 1765900000001
    return {
        "constants": _constants(),
        "frames": _frames(),
        "heads": _heads(),
        "requests": _requests(),
        "answers": _answers(),
        "stream_heads": _stream_heads(),
        "certificates": _certificates(),
        "tickets": _tickets(),
        "close_texts": _close_texts(),
    }


def _dump(vectors: dict[str, Any]) -> str:
    return json.dumps(vectors, indent=2, sort_keys=True) + "\n"


def test_peer_vectors_match_the_code():
    text = _dump(build_peer_vectors())
    if os.environ.get("STACKEMIC_WRITE_PEER_VECTORS") == "1":
        VECTORS.parent.mkdir(parents=True, exist_ok=True)
        VECTORS.write_text(text)
    assert VECTORS.read_text() == text


def test_peer_vector_certificates_parse_as_python_reads_them():
    vectors = build_peer_vectors()["certificates"]
    certificate = Certificate.from_json(vectors["valid"][0]["json"])
    assert certificate.issued_at_ms == 1765900000001
    for case in vectors["invalid"]:
        if case["reason"] == "parse":
            with pytest.raises(Exception):
                Certificate.from_json(case["json"])
