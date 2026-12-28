from __future__ import annotations

from types import SimpleNamespace

import pytest
from stackemic import POST, Stackemic
from stackemic.adapters.starlette import StarletteAdapter as StarletteAdapter
from stackemic.adapters.starlette.request import read_body_capped
from stackemic.runtime.serve.execution.payload import resolve_max_body_bytes


class _ChunkedRequest:
    def __init__(self, *, headers: dict[str, str], chunks: list[bytes]) -> None:
        self.headers = headers
        self._chunks = chunks

    def stream(self):
        async def _iter():
            for chunk in self._chunks:
                yield chunk
            yield b""

        return _iter()

    async def body(self) -> bytes:
        return b"".join(self._chunks)


def _route_spec(*, max_body_bytes: int | None = None) -> SimpleNamespace:
    return SimpleNamespace(
        owner="Payload",
        method_name="create",
        http_method="POST",
        options=SimpleNamespace(max_body_bytes=max_body_bytes),
    )


@pytest.mark.asyncio
async def test_default_limit_is_one_megabyte() -> None:
    request = _ChunkedRequest(
        headers={"content-type": "application/json"},
        chunks=[b"x" * (1024 * 1024 + 1)],
    )

    with pytest.raises(Exception) as exc:
        await read_body_capped(request, 1024 * 1024)

    assert getattr(exc.value, "status", None) == 413


def test_resolve_max_body_bytes_uses_stackemic_default() -> None:
    assert resolve_max_body_bytes(_route_spec(), 1024) == 1024


def test_resolve_max_body_bytes_uses_route_override() -> None:
    assert resolve_max_body_bytes(_route_spec(max_body_bytes=4096), 1024) == 4096


def test_resolve_max_body_bytes_rejects_invalid_override_type() -> None:
    with pytest.raises(ValueError, match="max_body_bytes must be an integer"):
        resolve_max_body_bytes(_route_spec(max_body_bytes=object()), 1024)


def test_invalid_global_max_body_bytes_fails_fast() -> None:
    with pytest.raises(ValueError, match="max_body_bytes must be > 0"):
        Stackemic(
            "invalid-body-cap",
            stacks=(),
            max_body_bytes=0,
            database=object(),
        )


def test_invalid_decorator_max_body_bytes_fails_fast() -> None:
    with pytest.raises(ValueError, match="max_body_bytes must be > 0"):

        @POST(max_body_bytes=0)
        def create(self, payload):
            return payload
