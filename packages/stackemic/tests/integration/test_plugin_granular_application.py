from __future__ import annotations

import pytest

try:
    from stackemic.tooling.testing.helpers import LifespanTestClient as TestClient

    STARLETTE_AVAILABLE = True
except Exception:
    STARLETTE_AVAILABLE = False

from stackemic import GET, BaseModel, Stack, Stackemic
from stackemic.plugins.auth import Auth
from stackemic.plugins.caching import Cache, cached
from stackemic.plugins.caching.backend import InMemoryCache
from stackemic.plugins.ratelimit import RateLimit
from stackemic.plugins.sdk import ModelAugmentation, PluginContribution
from stackemic.plugins.soft_delete import SoftDelete
from stackemic.plugins.timestamps import Timestamps
from stackemic.tooling.testing.helpers import testing_database_for

pytestmark = pytest.mark.skipif(not STARLETTE_AVAILABLE, reason="Starlette not installed")


def test_stack_scoped_model_plugin_applies_only_to_owned_stack_model():
    class ScopedA(BaseModel):
        __tablename__ = "granular_scoped_a"
        name: str

    class ScopedB(BaseModel):
        __tablename__ = "granular_scoped_b"
        name: str

    stack_a = Stack(ScopedA, plugins=[Timestamps()])
    stack_b = Stack(ScopedB)

    Stackemic(
        "granular-model-stack-scope",
        stacks=[stack_a, stack_b],
        database=testing_database_for([ScopedA, ScopedB]),
    )

    assert "created_at" in ScopedA.__table__.c
    assert "updated_at" in ScopedA.__table__.c
    assert "created_at" in ScopedB.__table__.c
    assert "updated_at" in ScopedB.__table__.c
    assert getattr(ScopedA, "_timestamps_plugin", False) is True
    assert getattr(ScopedB, "_timestamps_plugin", False) is False


def test_app_scoped_model_plugin_applies_to_all_stack_models():
    class AppScopedA(BaseModel):
        __tablename__ = "granular_app_scoped_a"
        name: str

    class AppScopedB(BaseModel):
        __tablename__ = "granular_app_scoped_b"
        name: str

    Stackemic(
        "granular-model-app-scope",
        stacks=[Stack(AppScopedA), Stack(AppScopedB)],
        plugins=[Timestamps()],
        database=testing_database_for([AppScopedA, AppScopedB]),
    )

    assert "created_at" in AppScopedA.__table__.c
    assert "updated_at" in AppScopedA.__table__.c
    assert "created_at" in AppScopedB.__table__.c
    assert "updated_at" in AppScopedB.__table__.c
    assert getattr(AppScopedA, "_timestamps_plugin", False) is True
    assert getattr(AppScopedB, "_timestamps_plugin", False) is True


def test_stack_scoped_rate_limit_overrides_app_limiter_without_leaking():
    calls: list[str] = []

    class AppLimitedModel(BaseModel):
        __tablename__ = "granular_app_limited"

        @GET("")
        def list(self):
            return {"stack": "app"}

    class StackLimitedModel(BaseModel):
        __tablename__ = "granular_stack_limited"

        @GET("")
        def list(self):
            return {"stack": "stack"}

    def app_limiter(spec, request, config):
        calls.append(f"app:{spec.owner}")
        return {
            "X-RateLimit-Limit": "10",
            "X-RateLimit-Remaining": "9",
            "X-RateLimit-Reset": "60",
        }

    def stack_limiter(spec, request, config):
        calls.append(f"stack:{spec.owner}")
        return {
            "X-RateLimit-Limit": "1",
            "X-RateLimit-Remaining": "0",
            "X-RateLimit-Reset": "60",
        }

    app_stack = Stack(AppLimitedModel)
    stack_scoped = Stack(
        StackLimitedModel,
        plugins=[RateLimit(default_limit="1/min", limiter=stack_limiter)],
    )

    app = Stackemic(
        "granular-rate-limit-precedence",
        stacks=[app_stack, stack_scoped],
        plugins=[RateLimit(default_limit="10/min", limiter=app_limiter)],
        database=testing_database_for([AppLimitedModel, StackLimitedModel]),
        prefix="/api",
        policy_defaults={"auth": {"enabled": False}},
    )
    client = TestClient(app.app)

    app_response = client.get("/api/granular_app_limited")
    stack_response = client.get("/api/granular_stack_limited")

    assert app_response.status_code == 200
    assert stack_response.status_code == 200
    assert calls == [
        "app:AppLimitedModel",
        "stack:StackLimitedModel",
    ]
    assert app._rate_limit_policies["app"] is app_limiter
    assert app._rate_limit_policies[stack_scoped._stack_scope_id] is stack_limiter


def test_stack_cache_disable_blocks_inherited_app_cache():
    calls: list[int] = []

    class CachedModel(BaseModel):
        __tablename__ = "granular_cache_disabled"

        @GET("")
        @cached()
        def list(self):
            calls.append(1)
            return {"count": len(calls)}

    app_cache = Cache(backend=InMemoryCache())
    stack = Stack(CachedModel, disabled_plugins=[Cache()])
    app = Stackemic(
        "granular-cache-disabled",
        stacks=[stack],
        plugins=[app_cache],
        database=testing_database_for([CachedModel]),
        prefix="/api",
        policy_defaults={"auth": {"enabled": False}},
    )

    client = TestClient(app.app)
    first = client.get("/api/granular_cache_disabled")
    second = client.get("/api/granular_cache_disabled")

    assert first.status_code == 200
    assert second.status_code == 200
    assert first.json() == {"count": 1}
    assert second.json() == {"count": 2}
    assert app._plugin_manager.get_plugin("cache", scope_id=stack._stack_scope_id) is None


def test_cache_diagnostics_scan_stack_and_route_only_endpoints():
    class Article(Stack(BaseModel)):
        __tablename__ = "granular_cache_article"

        @GET("")
        @cached()
        def list(self):
            return {"kind": "article"}

    class Health(Stack(BaseModel)):
        @GET("")
        @cached()
        def status(self):
            return {"kind": "health"}

    app = Stackemic(
        "granular-cache-diagnostics",
        stacks=[Article, Health],
        disabled_plugins=[Cache()],
        database=testing_database_for([Article, Health]),
        prefix="/api",
        policy_defaults={"auth": {"enabled": False}},
    )

    diagnostics = [item for item in app.plugin_diagnostics if item.plugin == "cache"]

    assert {item.scope for item in diagnostics} == {
        Article._stack_scope_id,
        Health._stack_scope_id,
    }
    locations = {location for item in diagnostics for location in item.locations}
    assert any(location.endswith("Article.list") for location in locations)
    assert any(location.endswith("Health.status") for location in locations)


def test_core_policy_callbacks_do_not_require_same_named_plugins():
    class CorePolicySurface(BaseModel):
        __tablename__ = "granular_core_policy_surface"

        @GET("", auth=True, events=True, audit=True, rate_limit="10/min")
        def status(self):
            return {"status": "ok"}

    def auth_policy(_spec, _request, _config):
        return None

    def events_policy(_stage, _spec, _payload):
        return None

    def rate_limit_policy(_spec, _request, _config):
        return {
            "X-RateLimit-Limit": "10",
            "X-RateLimit-Remaining": "9",
            "X-RateLimit-Reset": "60",
        }

    app = Stackemic(
        "granular-core-policy-surface",
        stacks=[Stack(CorePolicySurface)],
        auth_policy=auth_policy,
        events_policy=events_policy,
        rate_limit_policy=rate_limit_policy,
        database=testing_database_for([CorePolicySurface]),
        policy_defaults={"auth": {"enabled": False}},
    )

    assert not [
        item
        for item in app.plugin_diagnostics
        if item.plugin in {"auth", "events", "audit", "ratelimit"}
    ]


def test_explicit_configuration_plugin_without_config_reports_readiness_diagnostic():
    class ConfigurationRequiredModel(BaseModel):
        __tablename__ = "granular_configuration_required"

    app = Stackemic(
        "granular-configuration-required",
        stacks=[Stack(ConfigurationRequiredModel)],
        plugins=[Auth()],
        database=testing_database_for([ConfigurationRequiredModel]),
        policy_defaults={"auth": {"enabled": False}},
    )

    diagnostics = [item for item in app.plugin_diagnostics if item.plugin == "auth"]

    assert diagnostics
    assert diagnostics[0].code == "STACKEMIC_PLUGIN_CONFIGURATION_REQUIRED"
    assert any(usage.kind == "plugin-selection" for usage in app.plugin_usages)


def test_reused_authored_stack_warns_on_different_model_plugin_selection():
    class Shared(Stack(BaseModel)):
        __tablename__ = "granular_shared_authored_stack"

    Stackemic(
        "granular-shared-enabled",
        stacks=[Shared],
        plugins=[SoftDelete()],
        database=testing_database_for([Shared]),
        policy_defaults={"auth": {"enabled": False}},
    )
    assert "deleted_at" in Shared.__table__.c

    app = Stackemic(
        "granular-shared-disabled",
        stacks=[Shared],
        disabled_plugins=[SoftDelete()],
        database=testing_database_for([Shared]),
        policy_defaults={"auth": {"enabled": False}},
    )

    assert "deleted_at" in Shared.__table__.c
    diagnostics = [item for item in app.plugin_diagnostics if item.plugin == "soft_delete"]
    assert diagnostics
    assert "shared across applications" in diagnostics[0].behavior


def test_reused_authored_stack_warns_when_model_plugin_options_differ():
    class Shared(Stack(BaseModel)):
        __tablename__ = "granular_shared_option_change"

    def make_now(value):
        def now():
            return value

        return now

    Stackemic(
        "granular-shared-option-first",
        stacks=[Shared],
        plugins=[Timestamps(now_func=make_now("first"))],
        database=testing_database_for([Shared]),
        policy_defaults={"auth": {"enabled": False}},
    )

    app = Stackemic(
        "granular-shared-option-second",
        stacks=[Shared],
        plugins=[Timestamps(now_func=make_now("second"))],
        database=testing_database_for([Shared]),
        policy_defaults={"auth": {"enabled": False}},
    )

    diagnostics = [item for item in app.plugin_diagnostics if item.plugin == "timestamps"]
    assert diagnostics
    assert "shared across applications" in diagnostics[0].behavior


def test_slotted_custom_model_plugin_configuration_is_fingerprinted():
    class SlottedPlugin:
        __slots__ = ("clock",)
        name = "slotted_model"

        def __init__(self, clock):
            self.clock = clock

        def build(self, _ctx):
            def apply(model):
                model._slotted_model_plugin = self.clock
                return model

            return PluginContribution(
                model_augmentations=(ModelAugmentation(name=self.name, apply=apply),)
            )

    class Shared(Stack(BaseModel)):
        __tablename__ = "granular_shared_slotted_plugin"

    def make_clock(value):
        def clock():
            return value

        return clock

    Stackemic(
        "granular-shared-slotted-first",
        stacks=[Shared],
        plugins=[SlottedPlugin(make_clock("first"))],
        database=testing_database_for([Shared]),
        policy_defaults={"auth": {"enabled": False}},
    )

    app = Stackemic(
        "granular-shared-slotted-second",
        stacks=[Shared],
        plugins=[SlottedPlugin(make_clock("second"))],
        database=testing_database_for([Shared]),
        policy_defaults={"auth": {"enabled": False}},
    )

    diagnostics = [item for item in app.plugin_diagnostics if item.plugin == "slotted_model"]
    assert diagnostics
    assert "shared across applications" in diagnostics[0].behavior


def test_reused_authored_stack_with_equivalent_model_plugin_options_stays_quiet():
    class Shared(Stack(BaseModel)):
        __tablename__ = "granular_shared_option_same"

    def now():
        return None

    Stackemic(
        "granular-shared-equivalent-first",
        stacks=[Shared],
        plugins=[Timestamps(now_func=now)],
        database=testing_database_for([Shared]),
        policy_defaults={"auth": {"enabled": False}},
    )

    app = Stackemic(
        "granular-shared-equivalent-second",
        stacks=[Shared],
        plugins=[Timestamps(now_func=now)],
        database=testing_database_for([Shared]),
        policy_defaults={"auth": {"enabled": False}},
    )

    assert not [item for item in app.plugin_diagnostics if item.plugin == "timestamps"]


def _idempotency_diagnostics(*, plugins, disabled=None, app_disabled=None):
    from stackemic import POST

    class Charge(BaseModel):
        __tablename__ = "granular_idempotency_charge"

        @POST("", idempotency=True)
        def create(self):
            return {"ok": True}

    stack = Stack(Charge, disabled_plugins=disabled or [])
    app = Stackemic(
        "granular-idempotency-diagnostics",
        stacks=[stack],
        plugins=plugins,
        disabled_plugins=app_disabled or [],
        database=testing_database_for([Charge]),
        prefix="/api",
        policy_defaults={"auth": {"enabled": False}},
    )
    return [item for item in app.plugin_diagnostics if item.plugin == "idempotency"]


def test_root_installed_plugin_satisfies_stack_route_usage():
    from stackemic.plugins.idempotency import Idempotency

    assert _idempotency_diagnostics(plugins=[Idempotency()]) == []


def test_app_disabled_plugin_is_reported_for_stack_route_usage():
    from stackemic.plugins.idempotency import Idempotency

    diagnostics = _idempotency_diagnostics(plugins=[], app_disabled=[Idempotency()])

    assert [item.status for item in diagnostics] == ["disabled"]


def test_stack_disable_overrides_root_installed_plugin_in_diagnostics():
    from stackemic.plugins.idempotency import Idempotency

    diagnostics = _idempotency_diagnostics(plugins=[Idempotency()], disabled=[Idempotency()])

    assert [item.status for item in diagnostics] == ["disabled"]
