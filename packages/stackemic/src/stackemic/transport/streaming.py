"""The single Server-Sent Events encoder for route streams."""

from __future__ import annotations

import json
import logging
from typing import Any, AsyncIterator

from stackemic.adapters.sdk.serialization import to_json_compatible
from stackemic.core.execution.contracts import ExecutionStreamError

_logger = logging.getLogger(__name__)
SSE_MEDIA_TYPE = "text/event-stream"
_SERIALIZATION_FAILURE = {
    "detail": {
        "code": "internal_error",
        "message": "Internal server error",
        "status": 500,
    }
}
_SSE_PREFIXES = ("event:", "data:", "id:", "retry:", ":")


def sse_frame(value: Any) -> str:
    """Encode one handler value as one SSE data frame.

    A string that is already SSE-formatted passes through unchanged.
    """

    if isinstance(value, str):
        if value.lstrip().startswith(_SSE_PREFIXES):
            return value
        return f"data: {value}\n\n"
    return f"data: {json.dumps(to_json_compatible(value))}\n\n"


async def encode_sse(chunks: AsyncIterator[Any]) -> AsyncIterator[str]:
    """Encode a stream of handler values as SSE frames.

    An ``ExecutionStreamError`` becomes the final ``event: error`` frame. A value that
    cannot be serialized ends the stream with a redacted ``internal_error`` frame. The
    source iterator is always closed.
    """

    try:
        async for value in chunks:
            try:
                frame = sse_frame(value)
            except (TypeError, ValueError):
                _logger.exception("A stream item cannot be serialized: %s", type(value).__name__)
                yield f"event: error\ndata: {json.dumps(_SERIALIZATION_FAILURE)}\n\n"
                return
            yield frame
    except ExecutionStreamError as failure:
        yield f"event: error\ndata: {json.dumps(failure.payload)}\n\n"
    finally:
        aclose = getattr(chunks, "aclose", None)
        if aclose is not None:
            await aclose()


__all__ = ["SSE_MEDIA_TYPE", "encode_sse", "sse_frame"]
