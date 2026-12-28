"""Starlette response adaptation."""

from __future__ import annotations

from typing import Any

try:
    from starlette.responses import FileResponse, JSONResponse, Response, StreamingResponse
except ImportError:  # pragma: no cover
    FileResponse = None  # type: ignore
    JSONResponse = None  # type: ignore
    Response = None  # type: ignore
    StreamingResponse = None  # type: ignore

from stackemic.adapters.sdk import (
    SSE_MEDIA_TYPE,
    ExecutionFile,
    ExecutionResult,
    ExecutionStream,
    content_disposition,
    encode_sse,
    send_bytes_file,
    to_json_compatible,
)

if Response is not None:

    class BytesFileResponse(Response):
        """An in-memory file body that answers one byte range and HEAD."""

        async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
            await send_bytes_file(
                scope, send, content=bytes(self.body), raw_headers=self.raw_headers
            )


def adapt_streaming_response(result: ExecutionStream) -> Any:
    """Translate a transport-neutral stream into a Starlette response."""

    chunks = result.chunks
    if not hasattr(chunks, "__aiter__"):
        raise TypeError("Streaming execution must provide an async iterator of chunks.")
    frames = encode_sse(chunks)
    if StreamingResponse is None:
        return frames
    return StreamingResponse(
        frames,
        status_code=result.status,
        media_type=SSE_MEDIA_TYPE,
        headers=dict(result.headers),
    )


def adapt_file_response(result: ExecutionFile) -> Any:
    """Send a ``DownloadFile`` body with its media type and disposition."""

    file = result.file
    headers = {**dict(result.headers), "content-disposition": content_disposition(file)}
    if file.path is not None:
        return FileResponse(
            file.path,
            status_code=result.status,
            headers=headers,
            media_type=file.media_type,
        )
    if result.status == 200:
        return BytesFileResponse(file.content, headers=headers, media_type=file.media_type)
    return Response(
        file.content,
        status_code=result.status,
        headers=headers,
        media_type=file.media_type,
    )


def adapt_response(result: ExecutionResult | ExecutionStream | ExecutionFile) -> Any:
    if isinstance(result, ExecutionStream):
        return adapt_streaming_response(result)
    if isinstance(result, ExecutionFile):
        return adapt_file_response(result)

    if not isinstance(result, ExecutionResult):
        raise TypeError("Unsupported execution result type.")
    if result.prepared_response is not None:
        return result.prepared_response

    if result.status == 204:
        return Response(
            status_code=204,
            headers=dict(result.headers),
        )
    return JSONResponse(
        to_json_compatible(result.data),
        status_code=result.status,
        headers=dict(result.headers),
    )


__all__ = ["adapt_response"]
