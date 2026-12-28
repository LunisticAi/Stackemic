from __future__ import annotations

import ast
from pathlib import Path

from stackemic.adapters.sdk import RuntimeToolsConfig
from stackemic.adapters.starlette import StarletteAdapter
from stackemic.runtime.boot.app.assembly import build_adapter_context
from stackemic.runtime.codegen.catalog.runtime_project import build_runtime_project_ref


def _runtime_base(*, runtime_tools: RuntimeToolsConfig | None = None):
    from types import SimpleNamespace

    if runtime_tools is None:
        runtime_tools = RuntimeToolsConfig()

    return SimpleNamespace(
        name="app",
        config=_build_config(),
        database_runtime=SimpleNamespace(backend_name="sqlite"),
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
        max_body_bytes=1024,
        mode="dev",
        runtime_tools=runtime_tools,
        runtime_project_ref=build_runtime_project_ref(
            project_key="app",
            project_root=Path.cwd(),
        ),
        _plugin_manager=SimpleNamespace(has_lifespan_hooks=lambda: False),
        plugins=(),
        events=SimpleNamespace(),
        audit=SimpleNamespace(),
        error_mappings={},
        error_mapper=None,
    )


def _build_config():
    from stackemic.core.contracts.config import ConfigGraph, RouteSpec

    config = ConfigGraph()
    config.add_route(
        RouteSpec(
            id="item:list",
            owner="Item",
            path="/items",
            http_method="GET",
            method_name="list",
        )
    )
    return config


def _read_runtime_tools_source() -> str:
    source = Path(
        "packages/stackemic/src/stackemic/runtime/internal/adapter_surfaces.py"
    ).read_text(encoding="utf-8")
    return source


def test_runtime_tools_module_no_starlette_import() -> None:
    source = _read_runtime_tools_source()
    parsed = ast.parse(source)
    imports = [n for n in ast.walk(parsed) if isinstance(n, (ast.Import, ast.ImportFrom))]
    starlette_imports = [
        node
        for node in imports
        if any(alias.name.startswith("stackemic.adapters.starlette") for alias in node.names)
    ]
    assert not starlette_imports, "runtime tools still imports Starlette modules"


def test_starlette_adapter_mounts_internal_routes() -> None:
    runtime_tools = RuntimeToolsConfig(
        health=True,
        devtools=True,
        loopback=True,
        tokens=("token-1",),
    )
    instance = _runtime_base(runtime_tools=runtime_tools)
    context = build_adapter_context(
        instance,
        adapter=StarletteAdapter(),
        output_name="starlette",
        is_primary=True,
    )
    app = StarletteAdapter().build(context).target
    paths = {route.path for route in getattr(app, "routes", [])}
    assert "/_stackemic/health" in paths
    assert "/_stackemic/ready" in paths
    assert "/_stackemic/artifacts" in paths
    assert "/_stackemic/devtools/view" in paths
    assert "/_stackemic/runtime" in paths
