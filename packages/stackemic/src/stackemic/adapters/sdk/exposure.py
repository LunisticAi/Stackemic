from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal, Mapping


@dataclass(frozen=True)
class AdapterRouteExposure:
    route_id: str
    output_name: str
    adapter_name: str
    surface_name: str
    transport: Literal["http", "websocket", "mcp", "server", "browser"]
    visible: bool
    kind: str | None = None
    name: str | None = None
    tags: tuple[str, ...] = ()
    description: str | None = None
    metadata: Mapping[str, Any] = field(default_factory=dict)
