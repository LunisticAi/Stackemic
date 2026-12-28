from __future__ import annotations

from types import SimpleNamespace

from stackemic.runtime.serve.execution.payload import resolve_max_body_bytes
from stackemic.runtime.serve.execution.request import TransportInputError


def test_resolve_max_body_bytes_uses_route_override() -> None:
    spec = SimpleNamespace(options=SimpleNamespace(max_body_bytes=4096))
    assert resolve_max_body_bytes(spec, 1024) == 4096


def test_transport_input_error_exposes_headers() -> None:
    err = TransportInputError(413, "payload_too_large", "too big", {"Retry-After": "1"})
    assert err.status == 413
    assert err.code == "payload_too_large"
    assert err.headers["Retry-After"] == "1"
