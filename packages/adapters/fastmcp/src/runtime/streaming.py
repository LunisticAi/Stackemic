"""Execution-stream consumption shared by FastMCP tools, resources, and prompts."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from stackemic.adapters.sdk import ExecutionStream, ExecutionStreamError, to_json_compatible


@dataclass(frozen=True)
class CollectedMCPStream:
    chunks: list[Any]
    failure: ExecutionStreamError | None = None


async def collect_mcp_stream(stream: ExecutionStream) -> CollectedMCPStream:
    """Collect MCP result data while preserving failure and cancellation semantics."""

    chunks: list[Any] = []
    upstream = stream.chunks
    try:
        async for value in upstream:
            chunks.append(to_json_compatible(value))
    except ExecutionStreamError as failure:
        return CollectedMCPStream(chunks=chunks, failure=failure)
    finally:
        close = getattr(upstream, "aclose", None)
        if callable(close):
            await close()
    return CollectedMCPStream(chunks=chunks)


__all__ = ["CollectedMCPStream", "collect_mcp_stream"]
