"""Focused FastMCP tool-content compaction benchmarks.

Run with ``STACKEMIC_RUN_BENCHMARKS=1``.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from mcp.types import CallToolResult
from pydantic_core import to_json
from stackemic.adapters.fastmcp.content import (
    MCPToolContentPolicy,
    ToolContentSnapshotStore,
    render_tool_result,
)
from toon_format import decode as decode_toon
from toon_format import encode as encode_toon

pytestmark = pytest.mark.benchmark


def _uniform_records(count: int = 64) -> list[dict[str, Any]]:
    return [
        {
            "id": f"record-{index:03d}",
            "name": f"Customer {index:03d}",
            "status": "active",
            "region": "eu-west-1",
            "score": index % 10,
        }
        for index in range(count)
    ]


def _text(result: Any) -> str:
    return result.content[0].text


def test_uniform_records_toon_is_smaller_and_lossless() -> None:
    records = _uniform_records()
    json_text = to_json(records).decode("utf-8")
    toon_text = encode_toon(records)

    assert len(toon_text.encode("utf-8")) < len(json_text.encode("utf-8"))
    assert decode_toon(toon_text) == records
    print(
        "tool content compaction: "
        f"json={len(json_text.encode('utf-8'))}B "
        f"toon={len(toon_text.encode('utf-8'))}B"
    )


def test_adaptive_snapshot_reduces_initial_wire_and_preserves_resource_reads() -> None:
    value = {
        "metadata": {"source": "benchmark", "version": 1},
        "records": [
            {
                "id": f"record-{index:03d}",
                "payload": {
                    "message": f"event message {index:03d}",
                    "tags": ["stable", "uniform", "fastmcp"],
                },
            }
            for index in range(64)
        ],
    }
    policy = MCPToolContentPolicy(
        threshold_bytes=1024,
        object_page_size=1,
        array_page_size=8,
    )
    store = ToolContentSnapshotStore(policy)
    result = render_tool_result(
        value,
        policy,
        store,
        owner="benchmark",
        snapshot_resources=True,
    )
    inline_result = render_tool_result(
        value,
        MCPToolContentPolicy(decomposition="never"),
    )
    initial_text = _text(result)
    envelope = decode_toon(initial_text)
    snapshot_id = envelope["snapshot_id"]
    snapshot_wire_size = len(
        CallToolResult(
            content=result.content,
            structuredContent=result.structured_content,
        )
        .model_dump_json(by_alias=True, exclude_none=True)
        .encode("utf-8")
    )
    inline_wire_size = len(
        CallToolResult(
            content=inline_result.content,
            structuredContent=inline_result.structured_content,
        )
        .model_dump_json(by_alias=True, exclude_none=True)
        .encode("utf-8")
    )
    first_message = store.read(snapshot_id, path="/records/0/payload/message", owner="benchmark")
    last_message = store.read(snapshot_id, path="/records/63/payload/message", owner="benchmark")

    assert len(initial_text.encode("utf-8")) <= policy.threshold_bytes
    assert len(initial_text) < len(json.dumps(value, separators=(",", ":")))
    assert snapshot_wire_size < inline_wire_size
    assert result.structured_content == envelope
    assert envelope["kind"] == "stackemic.tool_result_snapshot"
    assert envelope["root"]["metadata"] == {
        "type": "object",
        "count": 2,
        "path": "/metadata",
    }
    assert first_message == "event message 000"
    assert last_message == "event message 063"
    print(
        "adaptive snapshot reads: "
        f"initial_text={len(initial_text)}B "
        f"snapshot_wire={snapshot_wire_size}B "
        f"inline_wire={inline_wire_size}B"
    )
