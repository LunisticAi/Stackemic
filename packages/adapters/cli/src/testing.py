from __future__ import annotations

from typing import Any, cast

from stackemic.adapters.sdk import Adapter
from stackemic.adapters.sdk.testing import (
    build_conformance_app,
)

from .adapter import TyperAdapter


def build_cli_test_app(
    *,
    adapter: TyperAdapter | None = None,
    routes: tuple[Any, ...] | None = None,
) -> tuple[Any, Any, tuple[Any, ...]]:
    resolved_adapter = adapter or TyperAdapter()
    bundle_or_none, executor, route_specs = build_conformance_app(
        cast(Adapter, resolved_adapter),
        routes=routes,
        supports_streaming=False,
        backend_name="cli",
        output_name="cli",
    )
    return bundle_or_none, executor, route_specs
