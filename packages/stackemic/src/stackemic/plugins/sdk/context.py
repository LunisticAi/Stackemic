from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal


@dataclass(frozen=True)
class PluginScope:
    kind: Literal["app", "stack"]
    id: str
    name: str
    stack_name: str | None = None


@dataclass(frozen=True)
class PluginContext:
    app: Any
    scope: PluginScope
    phase: Literal["model", "runtime"]
    database_backend: str
    base_model: type[Any]
    project_key: str | None
    adapter_names: tuple[str, ...]
    primary_adapter_name: str
