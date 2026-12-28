from __future__ import annotations

import dataclasses

from stackemic.plugins import PluginManager
from stackemic.plugins.sdk import PluginContext, PluginContribution


class _OrdinaryPlugin:
    name = "ordinary"

    def build(self, _ctx: PluginContext) -> PluginContribution:
        return PluginContribution(provided_capabilities=("ordinary",))


def _build(manager: PluginManager) -> PluginManager:
    manager.build(
        object(),
        database_backend="sqlite",
        base_model=object,
        project_key=None,
        adapter_names=("starlette",),
        primary_adapter_name="starlette",
    )
    return manager


def test_mode_only_plugin_contribution_fields_are_absent() -> None:
    names = {field.name for field in dataclasses.fields(PluginContribution)}

    assert "intent_handlers" not in names
    assert "adapter_capability_overrides" not in names
    assert "batch_lifecycle" not in names


def test_plugin_manager_has_no_mode_dispatch_extension_methods() -> None:
    manager = _build(PluginManager([_OrdinaryPlugin()]))

    assert not hasattr(manager, "intent_handlers")
    assert not hasattr(manager, "adapter_capability_overrides")
    assert not hasattr(manager, "batch_runtime_plugins")
    assert not hasattr(manager, "notify_batch_start")
    assert not hasattr(manager, "notify_batch_end")


def test_ordinary_plugin_contributions_still_compose() -> None:
    manager = _build(PluginManager([_OrdinaryPlugin()]))

    assert manager.provided_capabilities() == {"ordinary"}
