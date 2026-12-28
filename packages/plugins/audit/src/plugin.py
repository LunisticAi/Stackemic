from __future__ import annotations

from stackemic.plugins.sdk import PluginContext, PluginContribution


class Audit:
    name = "audit"

    def build(self, ctx: PluginContext) -> PluginContribution:
        return PluginContribution(provided_capabilities=("audit",))


__all__ = ["Audit"]
