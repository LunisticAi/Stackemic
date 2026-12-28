"""The single SSE encoder."""

from __future__ import annotations

import json
from typing import Any, AsyncIterator

import pytest
from pydantic import BaseModel
from stackemic.adapters.sdk import ExecutionStreamError, encode_sse
from stackemic.core.errors import StackemicError
from stackemic.transport.streaming import SSE_MEDIA_TYPE, sse_frame


class Reading(BaseModel):
    __serialization_exclude__ = {"secret"}

    visible: int
    secret: str = "s"


def test_media_type() -> None:
    assert SSE_MEDIA_TYPE == "text/event-stream"


def test_dict_becomes_a_data_frame() -> None:
    assert sse_frame({"a": 1}) == 'data: {"a": 1}\n\n'


def test_plain_string_becomes_a_data_frame() -> None:
    assert sse_frame("x") == "data: x\n\n"


def test_sse_formatted_string_passes_through() -> None:
    assert sse_frame("event: tick\ndata: 1\n\n") == "event: tick\ndata: 1\n\n"


def test_model_is_serialized_with_its_serialization_exclusions() -> None:
    assert json.loads(sse_frame(Reading(visible=1))[len("data: ") :]) == {"visible": 1}


def test_scalars_are_json() -> None:
    assert sse_frame(True) == "data: true\n\n"
    assert sse_frame(None) == "data: null\n\n"


async def _failing() -> AsyncIterator[Any]:
    yield {"n": 0}
    yield {"n": 1}
    raise ExecutionStreamError(
        StackemicError("gone", status=410, code="output_gone"),
        {"detail": {"code": "output_gone", "message": "gone", "status": 410}},
    )


@pytest.mark.asyncio
async def test_failure_becomes_the_final_error_frame() -> None:
    frames = [frame async for frame in encode_sse(_failing())]
    payload = {"detail": {"code": "output_gone", "message": "gone", "status": 410}}
    assert frames == [
        'data: {"n": 0}\n\n',
        'data: {"n": 1}\n\n',
        f"event: error\ndata: {json.dumps(payload)}\n\n",
    ]


@pytest.mark.asyncio
async def test_an_unserializable_item_ends_the_stream_with_a_redacted_frame() -> None:
    closed: list[bool] = []

    async def source() -> AsyncIterator[Any]:
        try:
            yield {"n": 0}
            yield {"bad": object()}
            yield {"n": 2}
        finally:
            closed.append(True)

    frames = [frame async for frame in encode_sse(source())]

    assert frames[0] == 'data: {"n": 0}\n\n'
    assert len(frames) == 2
    assert frames[1].startswith("event: error\n")
    assert '"code": "internal_error"' in frames[1]
    assert "object" not in frames[1]
    assert closed == [True]


@pytest.mark.asyncio
async def test_early_close_closes_the_source() -> None:
    closed: list[bool] = []

    async def source() -> AsyncIterator[Any]:
        try:
            yield 1
            yield 2
        finally:
            closed.append(True)

    chunks = source()
    frames = encode_sse(chunks)
    assert await frames.__anext__() == "data: 1\n\n"
    await frames.aclose()
    assert closed == [True]


def test_error_exposes_status_and_code() -> None:
    failure = ExecutionStreamError(
        StackemicError("gone", status=410, code="output_gone"),
        {"detail": {"code": "output_gone", "message": "gone", "status": 410}},
    )
    assert (failure.status, failure.code) == (410, "output_gone")
