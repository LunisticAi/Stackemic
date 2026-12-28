"""FastMCP testing helpers."""

from __future__ import annotations

from typing import Any

from stackemic.adapters.sdk.testing import build_conformance_app

from .adapter import FastMCPAdapter


def build_fastmcp_test_app(**kwargs: Any) -> Any:
    target, executor, routes = build_conformance_app(
        FastMCPAdapter(),
        supports_streaming=False,
        backend_name="fastmcp",
        **kwargs,
    )
    return target, executor, routes
