from __future__ import annotations

import tomllib
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from packaging.requirements import Requirement
from stackemic import GET, BaseModel, Stack, Stackemic
from stackemic.adapters.sdk import Adapter
from stackemic.core.errors import RateLimitError
from stackemic.core.execution.policies.contracts import PolicyPlugin
from stackemic.plugins import PluginManager
from stackemic.plugins.sdk import (
    PluginContext,
    PluginContribution,
    PluginScope,
    PluginState,
    ReadinessCheck,
)
from stackemic.plugins.sdk.contribution import ModelAugmentation
from stackemic.runtime.serve.context_services.audit import AuditAPI
from stackemic.runtime.serve.context_services.events import EventsAPI
from stackemic.tooling.testing.helpers import testing_database_for

from packages.stackemic.tests.conftest import make_test_documentation_contribution

ROOT = Path(__file__).resolve().parents[4]
CORE_CONCRETE_PLUGIN_MODULES = {
    "audit",
    "auth",
    "caching",
    "events",
    "idempotency",
    "logging",
    "middleware",
    "ratelimit",
    "scheduler",
    "soft_delete",
    "telemetry",
    "timestamps",
}
CORE_FORBIDDEN_PLUGIN_NAMESPACES = (
    "stackemic.plugins.builtin",
    "stackemic.plugins.webmcp",
)
INTENTIONAL_LEGACY_PLUGIN_REFERENCE_TESTS = {
    "test_background_removal_contract.py",
    "test_builtin_plugins_contract.py",
    "test_plugin_architecture.py",
}


def _workspace_projects() -> dict[str, dict[str, object]]:
    config = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    projects: dict[str, dict[str, object]] = {}
    for pattern in config["tool"]["uv"]["workspace"]["members"]:
        for package_root in ROOT.glob(pattern):
            manifest = package_root / "pyproject.toml"
            if not manifest.is_file():
                continue
            project = tomllib.loads(manifest.read_text(encoding="utf-8"))["project"]
            projects[str(project["name"])] = project
    return projects


def _assert_core_plugin_namespace_clean(plugin_root: Path) -> None:
    source_files = tuple(
        path for path in plugin_root.rglob("*.py") if "__pycache__" not in path.parts
    )
    assert not (plugin_root / "builtin").exists()
    assert not (plugin_root / "default").exists()
    assert not (plugin_root / "webmcp.py").exists()
    assert not (plugin_root / "extra").exists()
    assert not any(
        path.parent == plugin_root and path.stem in CORE_CONCRETE_PLUGIN_MODULES
        for path in source_files
    )
    assert all(
        not any(
            namespace in path.read_text(encoding="utf-8")
            for namespace in CORE_FORBIDDEN_PLUGIN_NAMESPACES
        )
        for path in source_files
    )


def test_core_contains_no_concrete_or_legacy_plugin_namespaces() -> None:
    plugin_root = ROOT / "packages" / "stackemic" / "src" / "stackemic" / "plugins"
    _assert_core_plugin_namespace_clean(plugin_root)


def test_maintained_test_consumers_use_canonical_plugin_namespaces() -> None:
    tests_root = ROOT / "packages" / "stackemic" / "tests"
    legacy_imports: list[str] = []
    for path in tests_root.rglob("*.py"):
        if path.name in INTENTIONAL_LEGACY_PLUGIN_REFERENCE_TESTS:
            continue
        source = path.read_text(encoding="utf-8")
        if "stackemic.plugins.builtin" in source:
            legacy_imports.append(str(path.relative_to(ROOT)))

    assert not legacy_imports, "Maintained tests import removed plugin namespace: " + ", ".join(
        sorted(legacy_imports)
    )


@pytest.mark.parametrize("fixture", ["default-directory", "flat-default-module"])
def test_core_plugin_namespace_guard_rejects_default_fixture(tmp_path: Path, fixture: str) -> None:
    plugin_root = tmp_path / "stackemic" / "plugins"
    if fixture == "default-directory":
        (plugin_root / "default").mkdir(parents=True)
    else:
        plugin_root.mkdir(parents=True)
        (plugin_root / "audit.py").write_text("class Audit: ...\n", encoding="utf-8")
    with pytest.raises(AssertionError):
        _assert_core_plugin_namespace_clean(plugin_root)


def test_workspace_plugin_and_installation_dependencies_are_acyclic() -> None:
    projects = _workspace_projects()
    graph = {
        name: {
            requirement.name
            for requirement_text in [
                *project.get("dependencies", []),
                *sum(project.get("optional-dependencies", {}).values(), []),
            ]
            for requirement in [Requirement(requirement_text)]
            if requirement.name in projects
        }
        for name, project in projects.items()
    }
    complete: set[str] = set()

    def visit(name: str, ancestors: tuple[str, ...]) -> None:
        assert name not in ancestors, "Distribution dependency cycle: " + " -> ".join(
            (*ancestors, name)
        )
        if name in complete:
            return
        for dependency in sorted(graph[name]):
            visit(dependency, (*ancestors, name))
        complete.add(name)

    for name in sorted(graph):
        visit(name, ())


@pytest.fixture(autouse=True)
def _disable_schema_bootstrap(monkeypatch):
    monkeypatch.setattr(
        "stackemic.runtime.boot.assemble.initialize_managed_schema_if_needed",
        lambda _app: None,
    )


_MODEL_COUNTER = 0


class _HeaderMiddleware:
    def __init__(self, app, *, header_name="x-plugin", header_value="1"):
        self.app = app
        self.header_name = header_name.encode("latin-1")
        self.header_value = str(header_value).encode("latin-1")

    async def __call__(self, scope, receive, send):
        async def send_with_header(message):
            if message["type"] == "http.response.start":
                headers = list(message.get("headers", []))
                headers.append((self.header_name, self.header_value))
                message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, send_with_header)


def _make_model(table_name: str = "plugin_items"):
    global _MODEL_COUNTER
    _MODEL_COUNTER += 1

    model_name = f"Item_{_MODEL_COUNTER}"
    unique_table_name = f"{table_name}_{_MODEL_COUNTER}"

    @GET("")
    def list_items(self):
        return {"ok": True}

    namespace = {
        "__tablename__": unique_table_name,
        "__annotations__": {"name": str},
        "list_items": list_items,
    }
    return type(model_name, (BaseModel,), namespace)


class _TracePolicyPlugin(PolicyPlugin):
    name = "trace"

    def before(self, context, config):
        context.response_headers["X-Trace"] = str(config.get("value", "1"))
        return {"X-Trace": str(config.get("value", "1"))}


class _TracePlugin:
    name = "trace"

    def build(self, _ctx: PluginContext) -> PluginContribution:
        return PluginContribution(policy_plugins=(_TracePolicyPlugin(),))


class _MiddlewarePlugin:
    name = "mw"

    def build(self, _ctx: PluginContext) -> PluginContribution:
        return PluginContribution(
            middlewares=((_HeaderMiddleware, {"header_name": "x-plugin", "header_value": "ok"}),)
        )


class _InvalidPolicyPlugin:
    name = "invalid_policy"

    def build(self, _ctx: PluginContext) -> PluginContribution:
        return PluginContribution(policy_plugins=("not-a-policy-plugin",))


class _InvalidMiddlewarePlugin:
    name = "invalid_mw"

    def build(self, _ctx: PluginContext) -> PluginContribution:
        return PluginContribution(middlewares=((_HeaderMiddleware, "not-dict"),))


class _InvalidExceptionPlugin:
    name = "invalid_exc"

    def build(self, _ctx: PluginContext) -> PluginContribution:
        return PluginContribution(exception_handlers=({RuntimeError("bad"): object()},))


class _ExceptionPlugin:
    name = "exc"

    def build(self, _ctx: PluginContext) -> PluginContribution:
        from starlette.responses import JSONResponse

        class PluginError(Exception):
            pass

        async def _handler(_request, exc):
            return JSONResponse({"detail": str(exc)}, status_code=418)

        self.error_type = PluginError
        return PluginContribution(exception_handlers=({PluginError: _handler},))


class _LifespanPlugin:
    name = "lifespan"

    @asynccontextmanager
    async def _lifespan(self, _app):
        yield

    def build(self, _ctx: PluginContext) -> PluginContribution:
        return PluginContribution(lifespan=(self._lifespan,))


class _ReadinessPlugin:
    name = "readiness"

    def __init__(self, ok: bool, code: str, name: str):
        self._ok = ok
        self._code = code
        self.name = name

    def build(self, _ctx: PluginContext) -> PluginContribution:
        return PluginContribution(
            readiness=(
                ReadinessCheck(
                    name="readiness",
                    run=lambda _app: (self._ok, self._code),
                    failure_code="plugin_readiness_failed",
                ),
            )
        )


class _FakeFastMCP:
    def __init__(self, name: str):
        self.name = name
        self.tools: dict[str, dict[str, object]] = {}
        self.resources: dict[str, dict[str, object]] = {}
        self.prompts: dict[str, dict[str, object]] = {}

    def tool(self, name_or_fn=None, **meta):
        def decorator(fn):
            name = name_or_fn or meta.get("name") or getattr(fn, "__name__", "tool")
            self.tools[name] = {"fn": fn, **meta}
            return fn

        if callable(name_or_fn):
            return decorator(name_or_fn)
        return decorator

    def resource(self, uri_or_fn=None, **meta):
        def decorator(fn):
            uri = uri_or_fn or meta.get("uri") or getattr(fn, "__name__", "resource")
            self.resources[uri] = {"fn": fn, **meta}
            return fn

        if callable(uri_or_fn):
            return decorator(uri_or_fn)
        return decorator

    def prompt(self, name_or_fn=None, **meta):
        def decorator(fn):
            name = name_or_fn or meta.get("name") or getattr(fn, "__name__", "prompt")
            self.prompts[name] = {"fn": fn, **meta}
            return fn

        if callable(name_or_fn):
            return decorator(name_or_fn)
        return decorator


class _ModelPhaseContextPlugin:
    name = "model_phase_context"

    def __init__(self, seen: dict[str, tuple[str, ...] | str]):
        self.seen = seen

    def build(self, ctx: PluginContext) -> PluginContribution:
        self.seen["adapter_names"] = ctx.adapter_names
        self.seen["primary_adapter_name"] = ctx.primary_adapter_name
        return PluginContribution(
            model_augmentations=(ModelAugmentation(name="noop", apply=lambda model: model),)
        )


class _ScopedBatchPlugin:
    name = "scoped_batch"

    def __init__(self):
        self.seen_intent_scopes = []
        self.seen_capability_scopes = []

    def build(self, ctx: PluginContext) -> PluginContribution:
        self.seen_intent_scopes.append(ctx.scope.id)
        self.seen_capability_scopes.append((ctx.scope.id, ctx.database_backend))
        return PluginContribution()


def _build_manager(manager: PluginManager) -> PluginManager:
    manager.build(
        object(),
        database_backend="sqlite",
        base_model=object,
        project_key=None,
        adapter_names=("starlette",),
        primary_adapter_name="starlette",
    )
    return manager


class TestPluginManager:
    def test_rejects_non_plugin_entries(self):
        with pytest.raises(TypeError, match="must be a Plugin instance"):
            PluginManager([object()])  # type: ignore[list-item]

    def test_the_manager_receives_objects_only(self):
        with pytest.raises(TypeError, match="must be a Plugin instance"):
            PluginManager([_TracePlugin])  # type: ignore[list-item]

    def test_rejects_duplicate_plugin_names(self):
        with pytest.raises(ValueError, match="Duplicate plugin name"):
            PluginManager([_TracePlugin(), _TracePlugin()])

    def test_allows_duplicate_plugin_names_across_scopes(self):
        scope_a = PluginScope(kind="stack", id="stack_a", name="StackA", stack_name="StackA")
        scope_b = PluginScope(kind="stack", id="stack_b", name="StackB", stack_name="StackB")
        manager = _build_manager(
            PluginManager([(scope_a, _TracePlugin()), (scope_b, _TracePlugin())])
        )
        assert len(manager.plugins) == 2

    def test_disabled_stack_scope_blocks_root_fallback(self):
        root_plugin = _TracePlugin()
        stack_scope = PluginScope(kind="stack", id="stack_a", name="StackA")
        disabled = PluginState(
            identity="trace",
            scope=stack_scope,
            status="disabled",
            source="disabled",
        )
        manager = _build_manager(PluginManager([root_plugin], disabled_states=[disabled]))

        assert manager.get_plugin("trace") is root_plugin
        assert manager.get_plugin("trace", scope_id="stack_a") is None
        assert manager.is_plugin_disabled("trace", scope_id="stack_a") is True

    def test_rejects_duplicate_plugin_names_within_same_scope(self):
        scope = PluginScope(kind="stack", id="stack_a", name="StackA", stack_name="StackA")
        with pytest.raises(ValueError, match="Duplicate plugin name 'trace' in scope 'StackA'"):
            PluginManager([(scope, _TracePlugin()), (scope, _TracePlugin())])

    def test_aggregates_plugin_outputs(self):
        manager = _build_manager(PluginManager([_TracePlugin(), _MiddlewarePlugin()]))
        app = object()
        policy_plugins = manager.policy_plugins(app)
        middlewares = manager.middlewares(app)
        assert len(policy_plugins) == 1
        assert isinstance(policy_plugins[0], PolicyPlugin)
        assert len(middlewares) == 1
        assert middlewares[0][0] is _HeaderMiddleware

    def test_rejects_invalid_policy_plugin_output(self):
        manager = _build_manager(PluginManager([_InvalidPolicyPlugin()]))
        with pytest.raises(TypeError, match="non-PolicyPlugin"):
            manager.policy_plugins(object())

    def test_rejects_invalid_middleware_output(self):
        manager = _build_manager(PluginManager([_InvalidMiddlewarePlugin()]))
        with pytest.raises(TypeError, match="middleware options"):
            manager.middlewares(object())

    def test_rejects_invalid_exception_handler_output(self):
        manager = _build_manager(PluginManager([_InvalidExceptionPlugin()]))
        with pytest.raises(TypeError, match="invalid exception type key"):
            manager.exception_handlers(object())

    def test_detects_lifespan_overrides(self):
        assert _build_manager(PluginManager([_TracePlugin()])).has_lifespan_hooks() is False
        assert _build_manager(PluginManager([_LifespanPlugin()])).has_lifespan_hooks() is True

    def test_plugins_receive_real_scope_and_database_context(self):
        app_plugin = _ScopedBatchPlugin()
        stack_plugin = _ScopedBatchPlugin()
        stack_scope = PluginScope(kind="stack", id="stack_a", name="StackA", stack_name="StackA")
        _build_manager(PluginManager([app_plugin, (stack_scope, stack_plugin)]))
        assert app_plugin.seen_intent_scopes == ["app"]
        assert stack_plugin.seen_intent_scopes == ["stack_a"]
        assert app_plugin.seen_capability_scopes == [("app", "sqlite")]
        assert stack_plugin.seen_capability_scopes == [("stack_a", "sqlite")]

    def test_describe_applications_includes_app_and_stack_scopes(self):
        app_plugin = _TracePlugin()
        stack_plugin = _TracePlugin()
        stack_scope = PluginScope(kind="stack", id="stack_a", name="StackA", stack_name="StackA")
        manager = _build_manager(PluginManager([app_plugin, (stack_scope, stack_plugin)]))

        applications = manager.describe_applications()

        assert [item["scope"]["kind"] for item in applications] == ["app", "stack"]
        assert applications[0]["id"] == "app:app:trace"
        assert applications[0]["adapter_extensions"] == {}
        assert applications[1]["id"] == "stack:stack_a:trace"
        assert applications[1]["scope"]["stack_name"] == "StackA"

    @pytest.mark.asyncio
    async def test_evaluate_readiness_stops_on_first_failure(self):
        manager = _build_manager(
            PluginManager(
                [
                    _ReadinessPlugin(True, "ok", "ready_ok"),
                    _ReadinessPlugin(False, "plugin_down", "ready_fail"),
                ]
            )
        )
        ok, code = await manager.evaluate_readiness(object())
        assert ok is False
        assert code == "plugin_down"


class TestStackemicPluginIntegration:
    @pytest.mark.skipif(
        not pytest.importorskip("starlette", reason="Starlette not installed"),
        reason="Starlette required",
    )
    def test_builtin_plugins_attach_accessors(self):
        Model = _make_model("plugin_accessors")
        app = Stackemic(
            "plugin-test", stacks=[Stack(Model)], database=testing_database_for([Model])
        )
        assert isinstance(app.audit, AuditAPI)
        assert isinstance(app.events, EventsAPI)

    def test_plugin_middleware_is_applied(self):
        from types import SimpleNamespace

        from stackemic.adapters.fastmcp import FastMCPAdapter

        class PrimaryAdapter(Adapter):
            name = "primary"
            output_kind = "asgi"

            def build(self, _ctx):
                class BareApp:
                    def __init__(self):
                        self.state = SimpleNamespace()
                        self.middlewares = []

                    def add_middleware(self, middleware_class, **options):
                        self.middlewares.append((middleware_class, options))

                from stackemic.adapters.sdk import AdapterBuildResult

                return AdapterBuildResult(
                    target=BareApp(),
                    documentation=make_test_documentation_contribution(
                        _ctx.output_name, _ctx.adapter_name
                    ),
                )

        Model = _make_model("plugin_middleware")
        app = Stackemic(
            "plugin-test",
            stacks=[Stack(Model)],
            database=testing_database_for([Model]),
            adapters=[PrimaryAdapter(), FastMCPAdapter()],
            plugins=[_MiddlewarePlugin()],
            policy_defaults={"auth": {"enabled": False}},
        )
        assert app.app.state.stackemic_instance is app
        assert any(
            entry[0] is _HeaderMiddleware
            and entry[1]["header_name"] == "x-plugin"
            and entry[1]["header_value"] == "ok"
            for entry in app.app.middlewares
        )
        assert not hasattr(app.outputs["fastmcp"].target, "state")

    def test_plugin_exception_handler_is_registered(self):
        from types import SimpleNamespace

        from stackemic.adapters.fastmcp import FastMCPAdapter

        class PrimaryAdapter(Adapter):
            name = "primary"
            output_kind = "asgi"

            def build(self, _ctx):
                class BareApp:
                    def __init__(self):
                        self.state = SimpleNamespace()
                        self.exception_handlers = {}

                    def add_middleware(self, middleware_class, **options):
                        return None

                    def add_exception_handler(self, exc_type, handler):
                        self.exception_handlers[exc_type] = handler

                from stackemic.adapters.sdk import AdapterBuildResult

                return AdapterBuildResult(
                    target=BareApp(),
                    documentation=make_test_documentation_contribution(
                        _ctx.output_name, _ctx.adapter_name
                    ),
                )

        exception_plugin = _ExceptionPlugin()
        Model = _make_model("plugin_exception")
        app = Stackemic(
            "plugin-test",
            stacks=[Stack(Model)],
            database=testing_database_for([Model]),
            adapters=[PrimaryAdapter(), FastMCPAdapter()],
            plugins=[exception_plugin],
        )
        handlers = getattr(app.app, "exception_handlers", {})
        assert getattr(exception_plugin, "error_type", None) in handlers
        assert app.app.state.stackemic_instance is app
        assert not hasattr(app.outputs["fastmcp"].target, "exception_handlers")

    def test_model_phase_plugin_context_sees_all_output_names_before_stack_registration(
        self, monkeypatch
    ):
        import stackemic.adapters.fastmcp.runtime.servers as server_module
        from stackemic.adapters.fastmcp import FastMCPAdapter

        seen: dict[str, tuple[str, ...] | str] = {}

        class _PrimaryAdapter(Adapter):
            name = "starlette"
            output_kind = "asgi"

            def build(self, _ctx):
                from types import SimpleNamespace

                class BareApp:
                    def __init__(self):
                        self.state = SimpleNamespace()
                        self.routes = []

                    def add_middleware(self, *args, **kwargs):
                        return None

                    def add_exception_handler(self, *args, **kwargs):
                        return None

                from stackemic.adapters.sdk import AdapterBuildResult

                return AdapterBuildResult(
                    target=BareApp(),
                    documentation=make_test_documentation_contribution(
                        _ctx.output_name, _ctx.adapter_name
                    ),
                )

        monkeypatch.setattr(server_module, "FastMCP", _FakeFastMCP)

        Model = _make_model("plugin_model_phase_context")
        Stackemic(
            "plugin-test",
            stacks=[Stack(Model)],
            database=testing_database_for([Model]),
            adapters=[_PrimaryAdapter(), FastMCPAdapter()],
            plugins=[_ModelPhaseContextPlugin(seen)],
            policy_defaults={"auth": {"enabled": False, "required": False}},
        )

        assert seen["adapter_names"] == ("starlette", "fastmcp", "clients")
        assert seen["primary_adapter_name"] == "starlette"

    @pytest.mark.skipif(
        not pytest.importorskip("starlette", reason="Starlette not installed"),
        reason="Starlette required",
    )
    def test_request_logging_constructor_path_adds_request_id_header(self):
        from stackemic.tooling.testing.helpers import LifespanTestClient as TestClient

        Model = _make_model("plugin_logging")
        app = Stackemic(
            "plugin-test",
            stacks=[Stack(Model)],
            database=testing_database_for([Model]),
            request_logging=True,
            policy_defaults={"auth": {"enabled": False}},
        )
        response = TestClient(app.app).get(f"/{Model.__tablename__}")
        assert response.status_code == 200
        assert "x-request-id" in response.headers
        assert response.headers["x-request-id"].strip()

    def test_installed_logging_deduplicates_request_middleware_defaults(self):
        Model = _make_model("plugin_logging_dedup")
        app = Stackemic(
            "plugin-test",
            stacks=[Stack(Model)],
            database=testing_database_for([Model]),
            request_logging=True,
            policy_defaults={"auth": {"enabled": False}},
        )

        middleware_names = [
            middleware.__name__ for middleware, _options in app._plugin_manager.middlewares(app)
        ]
        assert middleware_names.count("RequestLoggingMiddleware") == 1
        assert middleware_names.count("RequestIdMiddleware") == 1

    @pytest.mark.skipif(
        not pytest.importorskip("starlette", reason="Starlette not installed"),
        reason="Starlette required",
    )
    def test_rate_limit_plugin_enforces_default_limit(self):
        pytest.importorskip("stackemic.plugins.ratelimit")
        from stackemic.plugins.ratelimit import RateLimit
        from stackemic.tooling.testing.helpers import LifespanTestClient as TestClient

        Model = _make_model("plugin_rate_limit")
        calls = {"count": 0}

        def limiter(spec, request, config):
            calls["count"] += 1
            remaining = max(0, 2 - calls["count"])
            headers = {
                "X-RateLimit-Limit": "2",
                "X-RateLimit-Remaining": str(remaining),
                "X-RateLimit-Reset": "60",
            }
            if calls["count"] > 2:
                raise RateLimitError("Too many requests", retry_after=60)
            return headers

        app = Stackemic(
            "plugin-test",
            stacks=[Stack(Model)],
            database=testing_database_for([Model]),
            plugins=[RateLimit(default_limit="2/min", limiter=limiter)],
            policy_defaults={"auth": {"enabled": False}},
        )

        client = TestClient(app.app)
        endpoint = f"/{Model.__tablename__}"
        assert client.get(endpoint).status_code == 200
        assert client.get(endpoint).status_code == 200
        blocked = client.get(endpoint)
        assert blocked.status_code == 429

    def test_rate_limit_plugin_without_limiter_fails_during_startup(self):
        pytest.importorskip("stackemic.plugins.ratelimit")
        from stackemic.plugins.ratelimit import RateLimit

        Model = _make_model("plugin_rate_limit_missing_backend")

        with pytest.raises(RuntimeError, match="requires a limiter callable"):
            Stackemic(
                "plugin-test",
                stacks=[Stack(Model)],
                database=testing_database_for([Model]),
                plugins=[RateLimit(default_limit="2/min")],
                policy_defaults={"auth": {"enabled": False}},
            )

    def test_auth_plugin_works_with_default_session_factory(self):
        pytest.importorskip("stackemic.plugins.auth")
        from stackemic.plugins.auth import Auth, AuthConfig
        from stackemic.plugins.auth.providers import JWTConfig

        Model = _make_model("plugin_auth")
        cfg = AuthConfig(
            jwt=JWTConfig(secret_key="plugin-auth-secret-plugin-auth-secret"),
            user_model=Model,
        )
        app = Stackemic(
            "plugin-test",
            stacks=[Stack(Model)],
            database=testing_database_for([Model]),
            plugins=[Auth(cfg)],
        )
        assert app.auth is cfg

    def test_a_plugin_class_that_needs_configuration_is_refused(self):
        pytest.importorskip("stackemic.plugins.auth")
        from stackemic.plugins.auth import Auth

        Model = _make_model("plugin_auth_ctor")
        with pytest.raises(TypeError, match=r"plugins=: Auth needs its configuration"):
            Stackemic(
                "plugin-test",
                stacks=[Stack(Model)],
                database=testing_database_for([Model]),
                plugins=[Auth],
            )

    @pytest.mark.skipif(
        not pytest.importorskip("starlette", reason="Starlette not installed"),
        reason="Starlette required",
    )
    def test_plugins_accept_initialized_model_plugin_instance(self):
        pytest.importorskip("stackemic.plugins.timestamps")
        from stackemic.plugins.timestamps import Timestamps

        Model = _make_model("plugin_model_from_plugins")
        Stackemic(
            "plugin-test",
            stacks=[Stack(Model)],
            database=testing_database_for([Model]),
            plugins=[Timestamps()],
        )
        assert hasattr(Model, "created_at")

    def test_telemetry_constructor_option_is_removed(self):
        Model = _make_model("plugin_telemetry_removed")
        with pytest.raises(TypeError, match="telemetry=..."):
            Stackemic(
                "plugin-test",
                stacks=[Stack(Model)],
                database=testing_database_for([Model]),
                telemetry={"enabled": True},
            )

    def test_build_requires_plugin_contribution(self):
        class _BadPlugin:
            name = "bad"

            def build(self, _ctx):
                return {}

        manager = PluginManager([_BadPlugin()])
        with pytest.raises(TypeError, match="returned PluginContribution"):
            manager.build(
                object(),
                database_backend="sqlite",
                base_model=object,
                project_key=None,
                adapter_names=("starlette",),
                primary_adapter_name="starlette",
            )
