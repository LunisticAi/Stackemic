"""Tests for the rate-limit runtime plugin."""

from __future__ import annotations

import pytest

pytest.importorskip("stackemic.plugins.ratelimit")


class TestRateLimit:
    """Tests for RateLimit."""

    def test_plugin_has_correct_name(self):
        from stackemic.plugins.ratelimit import RateLimit

        plugin = RateLimit()
        assert plugin.name == "ratelimit"

    def test_plugin_configures_default_limit(self):
        from stackemic.plugins.ratelimit import RateLimit
        from stackemic.plugins.sdk import PluginContext, PluginScope

        plugin = RateLimit(default_limit="100/min")
        scope = PluginScope(kind="app", id="app", name="app")
        ctx = PluginContext(
            app=object(),
            scope=scope,
            phase="runtime",
            database_backend="sqlite",
            base_model=object,
            project_key=None,
            adapter_names=("starlette",),
            primary_adapter_name="starlette",
        )
        contribution = plugin.build(ctx)
        assert contribution.default_policies[0][1]["rate_limit"]["enabled"] is True
        assert contribution.default_policies[0][1]["rate_limit"]["limit"] == "100/min"
        assert contribution.runtime_initializers == (plugin._configure_limiter,)

        with pytest.raises(RuntimeError, match="requires a limiter callable"):
            contribution.runtime_initializers[0](object(), scope)

    def test_plugin_configures_limiter_callable(self):
        from stackemic.plugins.ratelimit import RateLimit
        from stackemic.plugins.sdk import PluginContext, PluginScope

        class App:
            rate_limit_policy = None
            _rate_limit_policies = {}

        def limiter(spec, request, config):
            return None

        app = App()
        plugin = RateLimit(limiter=limiter)
        scope = PluginScope(kind="app", id="app", name="app")
        ctx = PluginContext(
            app=app,
            scope=scope,
            phase="runtime",
            database_backend="sqlite",
            base_model=object,
            project_key=None,
            adapter_names=("starlette",),
            primary_adapter_name="starlette",
        )
        contribution = plugin.build(ctx)
        contribution.runtime_initializers[0](app, scope)

        assert app.rate_limit_policy is limiter


def test_ratelimit_module_no_longer_exports_decorator():
    import stackemic.plugins.ratelimit as ratelimit

    assert hasattr(ratelimit, "RateLimit")
    assert not hasattr(ratelimit, "rate_limit")
