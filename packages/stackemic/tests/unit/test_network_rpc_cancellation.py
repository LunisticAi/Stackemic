"""A cancelled peer request ends as cancelled, also when its answer arrives at that moment."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from stackemic.runtime.network import rpc


class _Stream:
    async def send(self, data: bytes) -> None:
        del data

    async def finish(self) -> None:
        return None


class _Connection:
    async def open_stream(self) -> _Stream:
        return _Stream()


async def _cancel_after_answer(monkeypatch: pytest.MonkeyPatch, turns: int) -> tuple[bool, bool]:
    waiting = asyncio.Event()
    answer: asyncio.Future[tuple[int, bytes]] = asyncio.get_running_loop().create_future()

    async def read_frame(stream: Any, *, max_bytes: int) -> tuple[int, bytes]:
        del stream, max_bytes
        waiting.set()
        return await answer

    monkeypatch.setattr(rpc, "read_frame", read_frame)
    monkeypatch.setattr(rpc, "decode_response", lambda payload, *, request_id: {})
    task = asyncio.create_task(
        rpc.request(_Connection(), "test.op", {}, max_bytes=1024, timeout=30)  # type: ignore[arg-type]
    )
    await waiting.wait()
    answer.set_result((rpc.FRAME_BYTES, b""))
    for _ in range(turns):
        await asyncio.sleep(0)
    accepted = task.cancel()
    await asyncio.wait({task})
    return accepted, task.cancelled()


@pytest.mark.parametrize("turns", range(6))
def test_a_request_never_loses_a_cancellation(monkeypatch: pytest.MonkeyPatch, turns: int) -> None:
    accepted, cancelled = asyncio.run(_cancel_after_answer(monkeypatch, turns))
    assert cancelled is accepted
