from __future__ import annotations

from typing import Protocol, runtime_checkable

from .context import PluginContext
from .contribution import PluginContribution


@runtime_checkable
class Plugin(Protocol):
    name: str

    def build(self, ctx: PluginContext) -> PluginContribution: ...
