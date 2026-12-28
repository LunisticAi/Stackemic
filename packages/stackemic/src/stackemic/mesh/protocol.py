from __future__ import annotations

import json
import uuid
from typing import Any, Mapping, Sequence

from .certificates import canonical_bytes
from .errors import PeerCallError, ProtocolError
from .framing import FRAME_BYTES, decode_head, encode_frame, encode_head

PEER_ALPN = b"stackemic/peer/2"
JOIN_ALPN = b"stackemic/join/2"
HELLO_TIMEOUT_SECONDS = 5.0
# A join claims an invite in the database and may cross a slow relay, so it has more time.
JOIN_TIMEOUT_SECONDS = 15.0
# The envelope (head and answer) format. It never changes: a new format needs a new ALPN.
ENVELOPE_VERSION = 2
# Message protocol versions that this Stackemic speaks, oldest first. A new version adds
# its number here and branches on ``PeerSession.protocol`` where the messages differ.
# 10 carries: member records and signed beats in network.heartbeat, "purpose" in network.hello,
# network.view, blob.pieces, jobs.status, jobs.cancel, the result of jobs.report, headers in
# network.call, lanes and txn in repl.pull, repl.nudge, version 4 certificates, "member" ("full"
# or "light") in network.hello and join.request, network.members, network.revocations, and
# connection close codes, and the job revision in jobs.offer and jobs.claim.
PEER_PROTOCOLS: tuple[int, ...] = (10,)
MAX_PROTOCOLS = 16
STREAM_KINDS = frozenset({"request", "stream", "service"})
MAX_ID_LENGTH = 64


def choose_protocol(mine: Sequence[int], theirs: Sequence[int]) -> int | None:
    """The highest protocol version that both nodes speak, or ``None``."""

    common = set(mine) & set(theirs)
    return max(common) if common else None


def _limit(data: bytes, max_bytes: int) -> bytes:
    if len(data) > max_bytes:
        raise ProtocolError("message exceeds the size limit")
    return data


def _load_object(data: bytes, label: str) -> dict[str, Any]:
    try:
        value = json.loads(data)
    except (ValueError, UnicodeDecodeError) as error:
        raise ProtocolError(f"{label} is not valid JSON") from error
    if not isinstance(value, dict):
        raise ProtocolError(f"{label} must be an object")
    return value


def encode_request(op: str, body: Mapping[str, Any], *, max_bytes: int) -> tuple[str, bytes]:
    request_id = str(uuid.uuid4())
    head = encode_head({"v": ENVELOPE_VERSION, "kind": "request", "op": op, "id": request_id})
    payload = _limit(canonical_bytes(dict(body)), max_bytes)
    return request_id, head + encode_frame(FRAME_BYTES, payload)


def check_head(head: Mapping[str, Any]) -> tuple[str, str]:
    """Return ``(kind, id)`` of a head in the envelope format, or raise ``ProtocolError``."""

    kind, head_id = head.get("kind"), head.get("id")
    if head.get("v") != ENVELOPE_VERSION or kind not in STREAM_KINDS:
        raise ProtocolError("stream head has an unsupported shape or version")
    if not isinstance(head_id, str) or not 0 < len(head_id) <= MAX_ID_LENGTH:
        raise ProtocolError("stream head id is malformed")
    return str(kind), head_id


def decode_request_body(payload: bytes) -> dict[str, Any]:
    return _load_object(payload, "request body")


def encode_response(request_id: str, body: Mapping[str, Any], *, max_bytes: int) -> bytes:
    data = canonical_bytes(
        {"v": ENVELOPE_VERSION, "id": request_id, "ok": True, "body": dict(body)}
    )
    return encode_frame(FRAME_BYTES, _limit(data, max_bytes))


def _error(request_id: str, code: str, message: str, status: int) -> dict[str, Any]:
    return {
        "v": ENVELOPE_VERSION,
        "id": request_id,
        "ok": False,
        "error": {"code": code, "message": message[:2048], "status": status},
    }


def encode_error(request_id: str, code: str, message: str, status: int) -> bytes:
    return encode_frame(FRAME_BYTES, canonical_bytes(_error(request_id, code, message, status)))


def _raise_or_body(value: Mapping[str, Any], *, expected_id: str) -> Mapping[str, Any]:
    if value.get("v") != ENVELOPE_VERSION or value.get("id") != expected_id:
        raise ProtocolError("answer does not match the request")
    if value.get("ok") is True:
        return value
    error = value.get("error")
    if value.get("ok") is not False or not isinstance(error, dict):
        raise ProtocolError("answer is malformed")
    status = error.get("status")
    raise PeerCallError(
        str(error.get("code", "internal_error")),
        str(error.get("message", "")),
        status if isinstance(status, int) and not isinstance(status, bool) else 500,
    )


def decode_response(payload: bytes, *, request_id: str) -> dict[str, Any]:
    value = _raise_or_body(_load_object(payload, "response"), expected_id=request_id)
    body = value.get("body")
    if not isinstance(body, dict):
        raise ProtocolError("response is malformed")
    return body


def encode_stream_open(kind: str, target: Mapping[str, Any]) -> tuple[str, bytes]:
    if kind not in ("stream", "service"):
        raise ValueError(f"unknown stream kind: {kind}")
    stream_id = str(uuid.uuid4())
    return stream_id, encode_head({"v": ENVELOPE_VERSION, "kind": kind, "id": stream_id, **target})


def encode_stream_accept(stream_id: str) -> bytes:
    return encode_head({"v": ENVELOPE_VERSION, "id": stream_id, "ok": True})


def encode_stream_refusal(stream_id: str, code: str, message: str, status: int) -> bytes:
    return encode_head(_error(stream_id, code, message[:1024], status))


def check_stream_answer(payload: bytes, *, stream_id: str) -> None:
    _raise_or_body(decode_head(payload), expected_id=stream_id)


__all__ = [
    "ENVELOPE_VERSION",
    "HELLO_TIMEOUT_SECONDS",
    "JOIN_TIMEOUT_SECONDS",
    "JOIN_ALPN",
    "MAX_PROTOCOLS",
    "PEER_ALPN",
    "PEER_PROTOCOLS",
    "STREAM_KINDS",
    "check_head",
    "check_stream_answer",
    "choose_protocol",
    "decode_request_body",
    "decode_response",
    "encode_error",
    "encode_request",
    "encode_response",
    "encode_stream_accept",
    "encode_stream_open",
    "encode_stream_refusal",
]
