"""Frames of the version 2 peer protocol: a kind byte, a big-endian length, and a payload."""

from __future__ import annotations

import json
import struct
from typing import Any, Protocol

from .certificates import canonical_bytes
from .errors import ProtocolError

FRAME_HEAD = 0
FRAME_TEXT = 1
FRAME_BYTES = 2
FRAME_CLOSE = 3
FRAME_PREFIX = struct.Struct(">BI")
MAX_HEAD_BYTES = 16 * 1024
MAX_CLOSE_BYTES = 1024
MAX_CLOSE_REASON_BYTES = 123

CLOSE_NORMAL = 1000
CLOSE_GOING_AWAY = 1001
CLOSE_PROTOCOL = 1002
CLOSE_ABNORMAL = 1006
CLOSE_POLICY = 1008
CLOSE_TOO_BIG = 1009
CLOSE_INTERNAL = 1011
CLOSE_TRY_AGAIN = 1013
CLOSE_IDLE = 4000
CLOSE_REVOKED = 4001
CLOSE_SUPERSEDED = 4002
CLOSE_EXPIRED = 4003


class _Readable(Protocol):
    async def read(self, limit: int) -> bytes: ...

    async def read_exact(self, size: int) -> bytes: ...


def encode_frame(kind: int, payload: bytes) -> bytes:
    if kind not in (FRAME_HEAD, FRAME_TEXT, FRAME_BYTES, FRAME_CLOSE):
        raise ValueError(f"unknown frame kind: {kind}")
    return FRAME_PREFIX.pack(kind, len(payload)) + payload


def encode_head(head: dict[str, Any]) -> bytes:
    payload = canonical_bytes(head)
    if len(payload) > MAX_HEAD_BYTES:
        raise ProtocolError("frame head exceeds the size limit")
    return encode_frame(FRAME_HEAD, payload)


def encode_close(code: int, reason: str) -> bytes:
    text = reason.encode("utf-8")[:MAX_CLOSE_REASON_BYTES].decode("utf-8", "ignore")
    return encode_frame(FRAME_CLOSE, canonical_bytes({"code": int(code), "reason": text}))


def close_text(code: int, reason: str) -> str:
    """The text of a connection close: ``"<code> <reason>"``, cut to the close limit."""

    text = f"{code} {reason}"
    return text.encode("utf-8")[:MAX_CLOSE_REASON_BYTES].decode("utf-8", "ignore")


def parse_close_text(text: str) -> tuple[int, str] | None:
    """The code and the reason of a close text, or ``None`` when the text has no code."""

    code, _, reason = text.partition(" ")
    return (int(code), reason) if code.isdigit() and len(code) == 4 else None


def decode_close(payload: bytes) -> tuple[int, str]:
    try:
        value = json.loads(payload)
    except (ValueError, UnicodeDecodeError) as error:
        raise ProtocolError("close frame is not valid JSON") from error
    code, reason = (
        (value.get("code"), value.get("reason")) if isinstance(value, dict) else (None, None)
    )
    if isinstance(code, bool) or not isinstance(code, int) or not isinstance(reason, str):
        raise ProtocolError("close frame is malformed")
    return code, reason


def decode_head(payload: bytes) -> dict[str, Any]:
    try:
        value = json.loads(payload)
    except (ValueError, UnicodeDecodeError) as error:
        raise ProtocolError("frame head is not valid JSON") from error
    if not isinstance(value, dict):
        raise ProtocolError("frame head must be an object")
    return value


def _limit_for(kind: int, max_bytes: int) -> int:
    if kind == FRAME_HEAD:
        return MAX_HEAD_BYTES
    if kind == FRAME_CLOSE:
        return MAX_CLOSE_BYTES
    if kind in (FRAME_TEXT, FRAME_BYTES):
        return max_bytes
    raise ProtocolError(f"unknown frame kind: {kind}")


async def read_frame(stream: _Readable, *, max_bytes: int) -> tuple[int, bytes] | None:
    """Read one frame; ``None`` when the stream ends cleanly before a frame starts."""

    prefix = b""
    while len(prefix) < FRAME_PREFIX.size:
        chunk = await stream.read(FRAME_PREFIX.size - len(prefix))
        if not chunk:
            if not prefix:
                return None
            raise ProtocolError("stream ended inside a frame")
        prefix += chunk
    kind, length = FRAME_PREFIX.unpack(prefix)
    if length > _limit_for(kind, max_bytes):
        raise ProtocolError("frame exceeds the size limit")
    payload = await stream.read_exact(length) if length else b""
    return kind, payload


__all__ = [
    "CLOSE_ABNORMAL",
    "CLOSE_EXPIRED",
    "CLOSE_GOING_AWAY",
    "CLOSE_IDLE",
    "CLOSE_INTERNAL",
    "CLOSE_NORMAL",
    "CLOSE_POLICY",
    "CLOSE_PROTOCOL",
    "CLOSE_REVOKED",
    "CLOSE_SUPERSEDED",
    "CLOSE_TOO_BIG",
    "CLOSE_TRY_AGAIN",
    "FRAME_BYTES",
    "FRAME_CLOSE",
    "FRAME_HEAD",
    "FRAME_PREFIX",
    "FRAME_TEXT",
    "MAX_CLOSE_BYTES",
    "MAX_CLOSE_REASON_BYTES",
    "MAX_HEAD_BYTES",
    "close_text",
    "decode_close",
    "decode_head",
    "encode_close",
    "encode_frame",
    "encode_head",
    "parse_close_text",
    "read_frame",
]
