from __future__ import annotations

from stackemic.plugins.sdk import PluginContext, PluginContribution


class Events:
    name = "events"

    def build(self, ctx: PluginContext) -> PluginContribution:
        return PluginContribution(provided_capabilities=("events",))


__all__ = ["Events"]
