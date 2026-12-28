from __future__ import annotations

import pytest
from stackemic.plugins.sdk import (
    ConfiguredPlugin,
    PluginConfigurationError,
    PluginContext,
    PluginContribution,
    PluginProvider,
    PluginProviderMetadata,
    PluginScope,
    PluginState,
    PluginUsage,
    discover_plugin_providers,
    plugin_provider,
    record_plugin_usage,
)
from stackemic.runtime.boot.app.applications import _clone_composed_plugin
from stackemic.runtime.plugins.diagnostics import reconcile_plugin_usage
from stackemic.runtime.plugins.selection import resolve_plugin_selection


class _Plugin:
    name = "fresh"

    def build(self, _ctx: PluginContext) -> PluginContribution:
        return PluginContribution()


@plugin_provider(identity="app_only", scopes=("app",), reason="application-owned provider")
class _AppOnlyPlugin:
    name = "app_only"

    def build(self, _ctx: PluginContext) -> PluginContribution:
        return PluginContribution()


class _Explosive(_Plugin):
    name = "explosive"

    def build(self, _ctx: PluginContext) -> PluginContribution:
        raise AssertionError("disabled plugin must not build")


class _ConfigurationRequired(_Plugin):
    name = "configuration_required"

    def is_ready(self) -> bool:
        return False


class _NestedOptionsPlugin(ConfiguredPlugin, name="nested_options", frozen=False):
    settings: dict[str, object]

    def build(self, _ctx: PluginContext) -> PluginContribution:
        return PluginContribution()


class _Uncopyable:
    def __deepcopy__(self, _memo):
        raise TypeError("uncopyable resource")


def test_non_factory_entry_point_is_rejected() -> None:
    provider = PluginProvider(
        PluginProviderMetadata(identity="fresh", entry_point="fresh"),
        _Plugin(),  # type: ignore[arg-type]
    )

    with pytest.raises(TypeError, match="not callable"):
        provider.create()


def test_provider_rejects_singleton_factory_result() -> None:
    singleton = _Plugin()
    provider = PluginProvider(
        PluginProviderMetadata(identity="fresh", entry_point="fresh"),
        lambda: singleton,
    )

    assert provider.create() is singleton
    with pytest.raises(TypeError, match="singleton"):
        provider.create()


def test_provider_rejects_reused_object_after_another_result() -> None:
    first = _Plugin()
    second = _Plugin()
    objects = iter((first, second, first))
    provider = PluginProvider(
        PluginProviderMetadata(identity="fresh", entry_point="fresh"),
        lambda: next(objects),
    )

    assert provider.create() is first
    assert provider.create() is second
    with pytest.raises(TypeError, match="singleton"):
        provider.create()


def test_provider_allows_fresh_short_lived_results() -> None:
    provider = PluginProvider(
        PluginProviderMetadata(identity="fresh", entry_point="fresh"),
        _Plugin,
    )

    for _ in range(100):
        provider.create()


def test_merge_clone_does_not_hide_nested_option_copy_failures() -> None:
    plugin = _NestedOptionsPlugin(settings={"resource": _Uncopyable(), "enabled": True})

    with pytest.raises(TypeError, match="uncopyable resource"):
        _clone_composed_plugin(plugin, "child")


def test_provider_rejects_identity_mismatch() -> None:
    class Other:
        name = "other"

        def build(self, _ctx: PluginContext) -> PluginContribution:
            return PluginContribution()

    provider = PluginProvider(
        PluginProviderMetadata(identity="fresh", entry_point="fresh"),
        Other,
    )

    with pytest.raises(ValueError, match="expected 'fresh'"):
        provider.create()


def test_disabled_object_wins_over_explicit_customization() -> None:
    explicit = _Plugin()
    disabled = _Plugin()
    selection = resolve_plugin_selection(
        explicit=[explicit],
        disabled=[disabled],
        providers=(),
        scope=PluginScope(kind="app", id="app", name="app"),
    )

    assert selection.entries == ()
    assert selection.states[0].status == "disabled"
    assert selection.usages[0].kind == "inactive-customization"


def test_explicit_object_replaces_installed_default() -> None:
    provider = PluginProvider(
        PluginProviderMetadata(identity="fresh", entry_point="fresh"),
        _Plugin,
    )
    explicit = _Plugin()
    selection = resolve_plugin_selection(
        explicit=[explicit],
        providers=(provider,),
        scope=PluginScope(kind="app", id="app", name="app"),
    )

    assert selection.entries == (
        (PluginScope(kind="app", id="app", name="app"), explicit, "explicit"),
    )
    assert selection.states[0].reason == "explicit object overrides installed default"


def test_explicit_configuration_required_object_is_recorded_for_diagnostics() -> None:
    plugin = _ConfigurationRequired()
    selection = resolve_plugin_selection(
        explicit=[plugin],
        providers=(),
        scope=PluginScope(kind="app", id="app", name="app"),
    )

    assert len(selection.usages) == 1
    usage = selection.usages[0]
    assert usage.plugin == "configuration_required"
    assert usage.kind == "plugin-selection"
    assert usage.scope == "app"
    assert usage.owner == "_ConfigurationRequired"
    assert usage.details == {"source": "explicit"}
    assert usage.source_location.endswith(":_ConfigurationRequired")
    diagnostics = reconcile_plugin_usage(selection.states, selection.usages)
    assert diagnostics[0].code == "STACKEMIC_PLUGIN_CONFIGURATION_REQUIRED"


def test_disabled_selection_never_builds_plugin() -> None:
    selection = resolve_plugin_selection(
        disabled=[_Explosive()],
        providers=(),
        scope=PluginScope(kind="app", id="app", name="app"),
    )

    assert selection.entries == ()


def test_provider_scope_contract_is_honored() -> None:
    provider = PluginProvider(
        PluginProviderMetadata(identity="fresh", entry_point="fresh", scopes=("app",)),
        _Plugin,
    )
    selection = resolve_plugin_selection(
        providers=(provider,),
        scope=PluginScope(kind="stack", id="stack_a", name="StackA"),
    )

    assert selection.entries == ()


def test_entry_point_provider_declaration_preserves_identity_scope_and_reason() -> None:
    class EntryPoint:
        name = "app_only"
        value = "tests:_AppOnlyPlugin"
        dist = type("Distribution", (), {"name": "third-party", "version": "1.2.3"})()

        @staticmethod
        def load():
            return _AppOnlyPlugin

    provider = discover_plugin_providers((EntryPoint(),))[0]

    assert provider.metadata.identity == "app_only"
    assert provider.metadata.scopes == ("app",)
    assert provider.metadata.reason == "application-owned provider"
    assert provider.metadata.distribution == "third-party"
    assert provider.metadata.version == "1.2.3"


def test_explicit_provider_object_rejects_unsupported_scope() -> None:
    with pytest.raises(PluginConfigurationError, match="does not support 'stack' scope"):
        resolve_plugin_selection(
            explicit=[_AppOnlyPlugin()],
            providers=(),
            scope=PluginScope(kind="stack", id="stack_a", name="StackA"),
        )


def test_usage_without_provider_is_reported() -> None:
    diagnostics = reconcile_plugin_usage(
        (),
        [PluginUsage(plugin="cache", kind="cached", source_location="Article.list")],
    )

    assert len(diagnostics) == 1
    assert diagnostics[0].code == "STACKEMIC_PLUGIN_INACTIVE"


def test_child_app_state_does_not_authorize_root_usage() -> None:
    diagnostics = reconcile_plugin_usage(
        [
            PluginState(
                identity="cache",
                scope=PluginScope(kind="app", id="application:child", name="child"),
                status="ready",
                source="installed",
            )
        ],
        [PluginUsage(plugin="cache", kind="cached", scope="app")],
    )

    assert len(diagnostics) == 1


def test_stack_state_does_not_fall_back_to_root_plugin_state() -> None:
    diagnostics = reconcile_plugin_usage(
        [
            PluginState(
                identity="cache",
                scope=PluginScope(kind="app", id="app", name="app"),
                status="ready",
                source="installed",
            )
        ],
        [PluginUsage(plugin="cache", kind="cached", scope="stack_missing")],
    )

    assert len(diagnostics) == 1


def test_usage_metadata_failure_is_not_silently_dropped() -> None:
    class ReadOnly:
        __slots__ = ()

    with pytest.raises(AttributeError):
        record_plugin_usage(ReadOnly(), plugin="cache", kind="cached")


def test_disabled_customization_diagnostic_does_not_recommend_ineffective_plugin() -> None:
    diagnostics = reconcile_plugin_usage(
        [
            PluginState(
                identity="cache",
                scope=PluginScope(kind="app", id="app", name="app"),
                status="disabled",
                source="disabled",
                reason="explicit disable wins over explicit customization",
            )
        ],
        [PluginUsage(plugin="cache", kind="inactive-customization")],
    )

    assert len(diagnostics) == 1
    assert "Remove disabled_plugins" in diagnostics[0].remedy
    assert "Pass an initialized cache plugin" not in diagnostics[0].remedy
