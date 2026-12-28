from __future__ import annotations

import pytest

pytest.importorskip("cryptography")

from stackemic.mesh import PeerCallError, ProtocolError
from stackemic.mesh.framing import (
    FRAME_BYTES,
    FRAME_HEAD,
    MAX_HEAD_BYTES,
    decode_head,
    encode_head,
)
from stackemic.mesh.protocol import (
    ENVELOPE_VERSION,
    JOIN_ALPN,
    MAX_PROTOCOLS,
    PEER_ALPN,
    PEER_PROTOCOLS,
    check_head,
    check_stream_answer,
    choose_protocol,
    decode_request_body,
    decode_response,
    encode_error,
    encode_request,
    encode_response,
    encode_stream_accept,
    encode_stream_open,
    encode_stream_refusal,
)


def _split(data: bytes) -> list[tuple[int, bytes]]:
    frames: list[tuple[int, bytes]] = []
    while data:
        kind, length = data[0], int.from_bytes(data[1:5], "big")
        frames.append((kind, data[5 : 5 + length]))
        data = data[5 + length :]
    return frames


def _payload(frame: bytes) -> bytes:
    ((kind, payload),) = _split(frame)
    assert kind == FRAME_BYTES
    return payload


def test_alpns_and_envelope_version_are_two():
    assert PEER_ALPN.endswith(b"/2") and JOIN_ALPN.endswith(b"/2")
    assert ENVELOPE_VERSION == 2


def test_peer_protocols_are_ten_only():
    assert PEER_PROTOCOLS == (10,)
    assert MAX_PROTOCOLS >= len(PEER_PROTOCOLS)


def test_choose_protocol_takes_the_highest_common_version():
    assert choose_protocol((2,), (2,)) == 2
    assert choose_protocol((7,), (2, 3, 7)) == 7
    assert choose_protocol((7,), (2, 6)) is None


def test_choose_protocol_without_a_common_version_is_none():
    assert choose_protocol((2,), (3,)) is None
    assert choose_protocol((2,), ()) is None


def test_request_head_and_body_round_trip():
    request_id, data = encode_request("network.call", {"a": 1}, max_bytes=1024)
    (head_kind, head_payload), (body_kind, body_payload) = _split(data)
    assert head_kind == FRAME_HEAD and body_kind == FRAME_BYTES
    head = decode_head(head_payload)
    assert head == {"v": 2, "kind": "request", "op": "network.call", "id": request_id}
    assert check_head(head) == ("request", request_id)
    assert decode_request_body(body_payload) == {"a": 1}


def test_response_round_trip_and_id_mismatch():
    data = _payload(encode_response("r1", {"x": [1]}, max_bytes=1024))
    assert decode_response(data, request_id="r1") == {"x": [1]}
    with pytest.raises(ProtocolError):
        decode_response(data, request_id="r2")


def test_error_response_raises_peer_call_error():
    data = _payload(encode_error("r1", "peer_unauthorized", "no", 403))
    with pytest.raises(PeerCallError) as raised:
        decode_response(data, request_id="r1")
    assert (raised.value.code, raised.value.message, raised.value.status) == (
        "peer_unauthorized",
        "no",
        403,
    )


def test_oversize_is_rejected():
    with pytest.raises(ProtocolError):
        encode_request("x", {"blob": "a" * 2000}, max_bytes=1024)
    with pytest.raises(ProtocolError):
        encode_response("r", {"blob": "a" * 2000}, max_bytes=1024)


@pytest.mark.parametrize("data", [b"", b"[]", b"3", b"\xff"])
def test_bad_request_bodies(data):
    with pytest.raises(ProtocolError):
        decode_request_body(data)


@pytest.mark.parametrize(
    "head",
    [
        {},
        {"v": 1, "kind": "request", "id": "a"},
        {"v": 2, "kind": "other", "id": "a"},
        {"v": 2, "kind": "request"},
        {"v": 2, "kind": "request", "id": ""},
        {"v": 2, "kind": "request", "id": "a" * 65},
        {"v": 2, "kind": "request", "id": 5},
    ],
)
def test_bad_heads(head):
    with pytest.raises(ProtocolError):
        check_head(head)


@pytest.mark.parametrize(
    "data",
    [
        b'{"v":2,"id":"r","ok":true,"body":3}',
        b'{"v":2,"id":"r","ok":false}',
        b'{"v":1,"id":"r","ok":true,"body":{}}',
        b"not json",
    ],
)
def test_bad_responses(data):
    with pytest.raises(ProtocolError):
        decode_response(data, request_id="r")


def test_stream_open_carries_its_target():
    stream_id, data = encode_stream_open("stream", {"route": "a.b", "payload": {"k": 1}})
    ((kind, payload),) = _split(data)
    assert kind == FRAME_HEAD
    head = decode_head(payload)
    assert head == {"v": 2, "kind": "stream", "id": stream_id, "route": "a.b", "payload": {"k": 1}}
    assert check_head(head) == ("stream", stream_id)
    service_id, data = encode_stream_open("service", {"service": "code"})
    assert decode_head(_split(data)[0][1])["service"] == "code"
    assert service_id != stream_id
    with pytest.raises(ValueError):
        encode_stream_open("request", {})


def test_stream_open_head_over_16_kib_is_a_protocol_error():
    with pytest.raises(ProtocolError):
        encode_stream_open("stream", {"route": "r", "payload": {"x": "a" * MAX_HEAD_BYTES}})
    with pytest.raises(ProtocolError):
        encode_head({"x": "a" * MAX_HEAD_BYTES})


def test_stream_accept_passes_and_refusal_raises_peer_call_error():
    accept = _split(encode_stream_accept("s1"))[0][1]
    check_stream_answer(accept, stream_id="s1")
    with pytest.raises(ProtocolError):
        check_stream_answer(accept, stream_id="s2")
    refusal = _split(encode_stream_refusal("s1", "stream_limit", "too many", 429))[0][1]
    with pytest.raises(PeerCallError) as raised:
        check_stream_answer(refusal, stream_id="s1")
    assert (raised.value.code, raised.value.message, raised.value.status) == (
        "stream_limit",
        "too many",
        429,
    )
