from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from stackemic.adapters import starlette as starlette
from stackemic.adapters.sdk import (
    Adapter,
    AdapterBuildResult,
    AdapterMount,
    AdapterOutput,
    AdapterSurface,
    RuntimeBindings,
)
from stackemic.adapters.sdk.documentation import (
    AdapterDocumentationContribution,
    AdapterDocumentationResult,
)
from stackemic.core.contracts.config import ConfigGraph, RouteSpec
from stackemic.runtime.boot.app.adapter_outputs import (
    attach_adapter_runtime_exports,
    build_adapter_outputs,
)
from stackemic.runtime.boot.app.assembly import build_adapter_context
from stackemic.runtime.codegen.catalog.runtime_project import RuntimeProjectRef
from stackemic.runtime.serve.execution import RouteExecutor


def _test_documentation_contribution(output_name: str, adapter_name: str):
    def project(_context):
        return AdapterDocumentationResult(
            document={
                "version": 1,
                "output_name": output_name,
                "adapter_name": adapter_name,
                "title": "Starlette test output",
                "description": "Explicit test contribution.",
                "status": "configured",
                "catalog_scope": "managed",
                "packages": [],
                "requirements": [],
                "surfaces": [],
                "entities": [],
            }
        )

    return AdapterDocumentationContribution(project=project)


def _runtime_base(
    *,
    name: str = "app",
    backend: str = "sqlite",
) -> SimpleNamespace:
    config = ConfigGraph()
    config.add_route(
        RouteSpec(
            id="users:GET:/users",
            owner="User",
            path="/users",
            http_method="GET",
            method_name="list",
        )
    )

    return SimpleNamespace(
        name=name,
        config=config,
        database_runtime=SimpleNamespace(backend_name=backend),
        prefix="",
        cors=False,
        session_factory=None,
        middlewares=[],
        exception_handlers={},
        resolve_auth_policy_for_route=lambda spec, request, config: None,
        resolve_auth_for_route=lambda spec, request, config: None,
        cleanup_auth_for_route=lambda spec, request, config: None,
        validation_policy=None,
        events_policy=None,
        resolve_rate_limit_for_route=lambda spec, request, config: None,
        policy_defaults={},
        policy_plugins=[],
        access=None,
        handler_wrappers=(),
        debug_errors=False,
        max_body_bytes=1_048_576,
        mode="dev",
        runtime_tools=SimpleNamespace(health=False, devtools=False),
        _plugin_manager=SimpleNamespace(
            has_lifespan_hooks=lambda: False,
            bind_private_method_capabilities=lambda app, service: None,
        ),
        plugins=(),
        events=SimpleNamespace(),
        audit=SimpleNamespace(),
        error_mappings={},
        error_mapper=None,
        runtime_project_ref=RuntimeProjectRef(
            key=f"{name}-runtime", project_root=Path.cwd().resolve()
        ),
        adapter_context=None,
    )


class RecordingAdapter(Adapter):
    name = "recording"
    output_kind = "asgi"

    def __init__(self) -> None:
        self.contexts = []

    def build(self, context):
        self.contexts.append(context)
        app = AppWithState(routes=[])
        return AdapterBuildResult(
            target=app,
            documentation=_test_documentation_contribution(
                context.output_name, context.adapter_name
            ),
        )


class AppWithState:
    def __init__(self, routes=None) -> None:
        self.routes = list(routes or [])
        self.state = SimpleNamespace()
        self.middlewares = []

    def add_middleware(self, *args, **kwargs):
        self.middlewares.append((args, kwargs))

    def add_exception_handler(self, exc_type, handler):
        self.middlewares.append(("exception", exc_type, handler))


def test_build_adapter_context_shape() -> None:
    instance = _runtime_base()
    context = build_adapter_context(
        instance,
        adapter=SimpleNamespace(name="starlette"),
        output_name="starlette",
        is_primary=True,
    )

    assert context.app_name == "app"
    assert context.adapter_name == "starlette"
    assert context.output_name == "starlette"
    assert context.is_primary is True
    assert context.debug_errors is False
    assert context.default_max_body_bytes == 1_048_576
    assert context.mode == "dev"
    assert isinstance(context.executor, RouteExecutor)
    assert isinstance(context.bindings, RuntimeBindings)
    assert context.bindings.backend_name == "sqlite"
    assert context.runtime_project_ref.key == "app-runtime"
    assert len(context.routes) == 1
    assert context.routes[0].path == "/users"


def test_custom_adapter_receives_adapter_context() -> None:
    instance = _runtime_base()
    adapter = RecordingAdapter()
    instance.adapters = {"recording": adapter}
    instance.primary_adapter_name = "recording"

    outputs = build_adapter_outputs(instance)

    assert isinstance(outputs["recording"].target, AppWithState)
    assert len(adapter.contexts) == 1
    assert adapter.contexts[0] is outputs["recording"].context
    assert outputs["recording"].target.state.stackemic_instance is instance
    assert outputs["recording"].target.state.stackemic_app_name == "app"


def test_old_shape_adapter_rejected() -> None:
    class LegacyAdapter:
        name = "legacy"
        output_kind = "asgi"

        def build_app(self, config, **kwargs):
            raise AssertionError("should not be called")

        def build_routes(self, config, **kwargs):
            raise AssertionError("should not be called")

    instance = _runtime_base()
    instance.adapters = {"legacy": LegacyAdapter()}
    instance.primary_adapter_name = "legacy"

    with pytest.raises(AttributeError, match="prepare_response"):
        build_adapter_outputs(instance)


def test_explicit_starlette_adapter_receives_single_output_build() -> None:
    seen: dict[str, Any] = {}
    seen["build_calls"] = 0

    class DummyAdapter(Adapter):
        name = "starlette"
        output_kind = "asgi"

        def __init__(self) -> None:
            seen["instance"] = self

        def build(self, context):
            seen["build_calls"] += 1
            return AdapterBuildResult(
                target=AppWithState(routes=[]),
                documentation=_test_documentation_contribution(
                    context.output_name, context.adapter_name
                ),
            )

    instance = _runtime_base()
    adapter = DummyAdapter()
    instance.adapters = {"starlette": adapter}
    instance.primary_adapter_name = "starlette"
    outputs = build_adapter_outputs(instance)

    assert isinstance(outputs["starlette"].target, AppWithState)
    assert "instance" in seen
    assert seen["build_calls"] == 1


def test_adapter_build_result_mounts_and_runtime_exports_are_normalized() -> None:
    export = object()
    mounted = AppWithState(routes=[])

    class MountedAdapter(Adapter):
        name = "mounted"
        output_kind = "asgi"

        def build(self, context):
            return AdapterBuildResult(
                target=AppWithState(routes=[]),
                documentation=_test_documentation_contribution(
                    context.output_name, context.adapter_name
                ),
                mounts=(AdapterMount(path="/mounted", app=mounted, metadata={"kind": "test"}),),
                runtime_exports={"generated": export},
                metadata={"owner": "adapter"},
                surfaces=(
                    AdapterSurface(target=object(), kind="asgi", metadata={"role": "admin"}),
                ),
            )

    instance = _runtime_base()
    adapter = MountedAdapter()
    instance.adapters = {"mounted": adapter}
    instance.primary_adapter_name = "mounted"

    outputs = build_adapter_outputs(instance)

    assert outputs["mounted"].mounts[0].path == "/mounted"
    assert outputs["mounted"].mounts[0].metadata == {"kind": "test"}
    assert outputs["mounted"].runtime_exports == {"generated": export}
    assert outputs["mounted"].metadata == {"owner": "adapter"}
    assert len(outputs["mounted"].surfaces) == 1
    assert outputs["mounted"].surfaces[0].kind == "asgi"
    assert outputs["mounted"].surfaces[0].metadata == {"role": "admin"}


def test_adapter_build_rejects_legacy_raw_target_shape() -> None:
    class RawTargetAdapter(Adapter):
        name = "raw"
        output_kind = "asgi"

        def build(self, context):
            return AppWithState(routes=[])

    instance = _runtime_base()
    instance.adapters = {"raw": RawTargetAdapter()}
    instance.primary_adapter_name = "raw"

    with pytest.raises(
        TypeError, match="Adapter 'raw' build\\(ctx\\) must return AdapterBuildResult"
    ):
        build_adapter_outputs(instance)


def test_adapter_runtime_exports_attach_to_instance_generically() -> None:
    instance = _runtime_base()
    output = AdapterOutput(
        name="custom",
        adapter_name="custom",
        kind="server",
        target=object(),
        context=object(),
        is_primary=False,
        documentation=_test_documentation_contribution("custom", "custom"),
        runtime_exports={"cli": object()},
    )

    attach_adapter_runtime_exports(instance, {"custom": output})

    assert instance.cli is output.runtime_exports["cli"]


def test_adapter_runtime_exports_reject_reserved_runtime_names() -> None:
    instance = _runtime_base()
    output = AdapterOutput(
        name="custom",
        adapter_name="custom",
        kind="server",
        target=object(),
        context=object(),
        is_primary=False,
        documentation=_test_documentation_contribution("custom", "custom"),
        runtime_exports={"app": object()},
    )

    with pytest.raises(TypeError, match="conflicts with Stackemic runtime state"):
        attach_adapter_runtime_exports(instance, {"custom": output})
