from __future__ import annotations

import asyncio

import pytest
from stackemic.mesh.errors import ProtocolError
from stackemic.mesh.framing import (
    CLOSE_NORMAL,
    CLOSE_REVOKED,
    FRAME_BYTES,
    FRAME_CLOSE,
    FRAME_HEAD,
    FRAME_TEXT,
    MAX_CLOSE_BYTES,
    MAX_CLOSE_REASON_BYTES,
    MAX_HEAD_BYTES,
    close_text,
    decode_close,
    decode_head,
    encode_close,
    encode_frame,
    encode_head,
    parse_close_text,
    read_frame,
)


class _Chunked:
    def __init__(self, data: bytes, chunk: int) -> None:
        self._data = data
        self._chunk = chunk

    async def read(self, limit: int) -> bytes:
        size = min(limit, self._chunk, len(self._data))
        out, self._data = self._data[:size], self._data[size:]
        return out

    async def read_exact(self, size: int) -> bytes:
        out = b""
        while len(out) < size:
            piece = await self.read(size - len(out))
            if not piece:
                raise ProtocolError("stream ended inside a frame")
            out += piece
        return out


def _run(coro):
    return asyncio.run(coro)


@pytest.mark.parametrize("chunk", [1, 2, 7])
def test_a_frame_round_trips_in_any_chunking(chunk: int) -> None:
    data = (
        encode_head({"v": 2, "kind": "request"})
        + encode_frame(FRAME_TEXT, "héllo".encode())
        + encode_frame(FRAME_BYTES, b"")
        + encode_close(1000, "bye")
    )

    async def go():
        stream = _Chunked(data, chunk)
        frames = []
        while (frame := await read_frame(stream, max_bytes=1024)) is not None:
            frames.append(frame)
        return frames

    frames = _run(go())
    assert [kind for kind, _ in frames] == [FRAME_HEAD, FRAME_TEXT, FRAME_BYTES, FRAME_CLOSE]
    assert decode_head(frames[0][1]) == {"v": 2, "kind": "request"}
    assert frames[1][1].decode() == "héllo"
    assert frames[2][1] == b""
    assert decode_close(frames[3][1]) == (1000, "bye")


def test_a_clean_end_before_a_frame_is_none() -> None:
    assert _run(read_frame(_Chunked(b"", 1), max_bytes=10)) is None


@pytest.mark.parametrize("cut", [1, 3, 6])
def test_an_end_inside_a_frame_is_a_protocol_error(cut: int) -> None:
    data = encode_frame(FRAME_BYTES, b"abcdef")[:cut]
    with pytest.raises(ProtocolError):
        _run(read_frame(_Chunked(data, 2), max_bytes=100))


def test_each_kind_has_its_size_limit() -> None:
    def prefixed(kind: int, size: int) -> bytes:
        return encode_frame(kind, b"x" * size)

    with pytest.raises(ProtocolError):
        _run(read_frame(_Chunked(prefixed(FRAME_HEAD, MAX_HEAD_BYTES + 1), 4096), max_bytes=10**6))
    with pytest.raises(ProtocolError):
        _run(
            read_frame(_Chunked(prefixed(FRAME_CLOSE, MAX_CLOSE_BYTES + 1), 4096), max_bytes=10**6)
        )
    with pytest.raises(ProtocolError):
        _run(read_frame(_Chunked(prefixed(FRAME_TEXT, 11), 4096), max_bytes=10))
    with pytest.raises(ProtocolError):
        _run(read_frame(_Chunked(prefixed(FRAME_BYTES, 11), 4096), max_bytes=10))
    assert (
        _run(read_frame(_Chunked(prefixed(FRAME_HEAD, MAX_HEAD_BYTES), 4096), max_bytes=10))
        is not None
    )
    assert _run(read_frame(_Chunked(prefixed(FRAME_BYTES, 10), 4096), max_bytes=10)) is not None


def test_an_unknown_kind_is_refused() -> None:
    with pytest.raises(ValueError):
        encode_frame(9, b"")
    with pytest.raises(ProtocolError):
        _run(read_frame(_Chunked(b"\x09\x00\x00\x00\x00", 5), max_bytes=10))


def test_close_reason_is_cut_to_123_bytes_on_a_character_boundary() -> None:
    frame = encode_close(1008, "é" * 100)
    code, reason = decode_close(frame[5:])
    assert code == 1008
    assert len(reason.encode()) <= MAX_CLOSE_REASON_BYTES
    assert reason == "é" * 61
    assert len(frame) - 5 <= MAX_CLOSE_BYTES


def test_oversize_head_is_refused_on_encode() -> None:
    with pytest.raises(ProtocolError):
        encode_head({"x": "y" * MAX_HEAD_BYTES})


def test_malformed_close_and_head_payloads_are_protocol_errors() -> None:
    for payload in (b"nope", b"[]", b'{"code": true, "reason": ""}', b'{"code": 1}'):
        with pytest.raises(ProtocolError):
            decode_close(payload)
    with pytest.raises(ProtocolError):
        decode_head(b"[]")
    with pytest.raises(ProtocolError):
        decode_head(b"\xff")


def test_close_text_round_trip():
    assert close_text(CLOSE_REVOKED, "revoked") == "4001 revoked"
    assert parse_close_text("4001 revoked") == (CLOSE_REVOKED, "revoked")
    assert parse_close_text(close_text(CLOSE_NORMAL, "left the view")) == (
        CLOSE_NORMAL,
        "left the view",
    )
    assert parse_close_text("1000 ") == (CLOSE_NORMAL, "")


def test_close_text_is_cut_to_the_reason_limit():
    text = close_text(CLOSE_NORMAL, "x" * 500)
    assert len(text.encode("utf-8")) == MAX_CLOSE_REASON_BYTES
    assert text.startswith("1000 xxx")
    wide = close_text(CLOSE_NORMAL, chr(233) * 500)
    assert len(wide.encode("utf-8")) <= MAX_CLOSE_REASON_BYTES
    assert parse_close_text(wide)[0] == CLOSE_NORMAL


@pytest.mark.parametrize("text", ["", "bye", "100 short", "10000 long", "abcd word", "-100 x"])
def test_parse_close_text_refuses_other_text(text):
    assert parse_close_text(text) is None
