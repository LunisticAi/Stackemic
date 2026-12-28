from __future__ import annotations

import functools
import sys
from typing import Any

import pytest
from stackemic.tooling.commands.app_lifecycle import (
    LIFECYCLE_KWARGS,
    LifecycleContext,
    is_application_factory,
    load_app_with_lifecycle,
)


class _AsgiInstance:
    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        return None


_asgi_instance = _AsgiInstance()


async def _asgi_function(scope: Any, receive: Any, send: Any) -> None:
    return None


def _sync_asgi_wrapper(scope: Any, receive: Any, send: Any) -> Any:
    return _asgi_function(scope, receive, send)


async def _asgi_with_option(scope: Any, receive: Any, send: Any, option: Any = None) -> None:
    return None


async def _async_factory() -> str:
    return "built"


def _factory_no_args() -> str:
    return "built"


def _factory_var_kwargs(**kwargs: Any) -> dict[str, Any]:
    return dict(kwargs)


def _factory_required_arg(required_arg: str) -> str:
    return required_arg


def _factory_typed_kwargs(mode: str, runtime_origin: str | None = None) -> dict[str, Any]:
    return {"mode": mode, "runtime_origin": runtime_origin}


class _AppWithAppAndOutputs:
    app = None
    outputs = {}


class _AppWithMcp:
    mcp = "mcp-stub"


class _AppWithoutMcp:
    pass


class _AppWithApp:
    app = "asgi-app"


class _AsgiCallableApp:
    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        pass


_app_with_app_instance = _AppWithApp()


MODULE = __name__


def test_lifecycle_context_defaults() -> None:
    ctx = LifecycleContext()
    assert ctx.mode is None
    assert ctx.project_root is None
    assert ctx.workspace_path is None
    assert ctx.database_path is None
    assert ctx.cache_dir is None
    assert ctx.service_home is None
    assert ctx.runtime_origin is None


def test_lifecycle_context_fields() -> None:
    ctx = LifecycleContext(
        mode="development",
        project_root="/tmp/project",
        workspace_path="/tmp/workspace",
        database_path="/tmp/db.sqlite",
        cache_dir="/tmp/cache",
        service_home="/tmp/service",
        runtime_origin="http://localhost:8000",
    )
    assert ctx.mode == "development"
    assert ctx.project_root == "/tmp/project"
    assert ctx.workspace_path == "/tmp/workspace"
    assert ctx.database_path == "/tmp/db.sqlite"
    assert ctx.cache_dir == "/tmp/cache"
    assert ctx.service_home == "/tmp/service"
    assert ctx.runtime_origin == "http://localhost:8000"


def test_lifecycle_kwargs_set_matches_context_fields() -> None:
    assert LIFECYCLE_KWARGS == {
        "mode",
        "project_root",
        "workspace_path",
        "database_path",
        "cache_dir",
        "service_home",
        "runtime_origin",
    }


def test_loads_app_object_via_module_attribute() -> None:
    import json

    obj = load_app_with_lifecycle("json:decoder")
    import json.decoder

    assert obj is json.decoder


def test_raises_on_missing_colon() -> None:
    with pytest.raises(ValueError, match="Expected format module:attribute"):
        load_app_with_lifecycle("no_colon_here")


def test_raises_on_missing_attribute() -> None:
    with pytest.raises(ValueError, match="not found"):
        load_app_with_lifecycle("json:NonExistentAttribute")


def test_invokes_factory_without_context() -> None:
    result = load_app_with_lifecycle(f"{MODULE}:_factory_no_args")
    assert result == "built"


def test_invokes_factory_with_var_kwargs() -> None:
    ctx = LifecycleContext(mode="development", project_root="/tmp/project")
    result = load_app_with_lifecycle(f"{MODULE}:_factory_var_kwargs", context=ctx)
    assert result == {"mode": "development", "project_root": "/tmp/project"}


def test_filters_to_accepted_lifecycle_kwargs() -> None:
    ctx = LifecycleContext(
        mode="production",
        project_root="/tmp/p",
        database_path="/tmp/db.sqlite",
        runtime_origin="http://localhost:9000",
    )
    result = load_app_with_lifecycle(f"{MODULE}:_factory_typed_kwargs", context=ctx)
    assert result == {"mode": "production", "runtime_origin": "http://localhost:9000"}


def test_fails_when_factory_accepts_no_lifecycle_kwargs() -> None:
    ctx = LifecycleContext(mode="development")
    with pytest.raises(TypeError, match="accepts no lifecycle kwargs"):
        load_app_with_lifecycle(f"{MODULE}:_factory_required_arg", context=ctx)


def test_skips_factory_when_already_app_object() -> None:
    result = load_app_with_lifecycle(f"{MODULE}:_AppWithAppAndOutputs")
    assert result is _AppWithAppAndOutputs


def test_validates_mcp_surface_passes() -> None:
    result = load_app_with_lifecycle(f"{MODULE}:_AppWithMcp", surface="mcp")
    assert hasattr(result, "mcp")
    assert result.mcp == "mcp-stub"


def test_raises_when_mcp_surface_missing() -> None:
    with pytest.raises(ValueError, match="does not expose an mcp facade"):
        load_app_with_lifecycle(f"{MODULE}:_AppWithoutMcp", surface="mcp")


def test_validates_asgi_surface_via_app_attr() -> None:
    result = load_app_with_lifecycle(f"{MODULE}:_app_with_app_instance", surface="asgi")
    assert result is _app_with_app_instance
    assert result.app == "asgi-app"


def test_validates_asgi_surface_via_callable() -> None:
    result = load_app_with_lifecycle(f"{MODULE}:_AsgiCallableApp", surface="asgi")
    assert callable(result)
    assert isinstance(result, _AsgiCallableApp)


def test_asgi_surface_raises_when_neither_app_nor_callable() -> None:
    with pytest.raises(ValueError, match="not ASGI-callable"):
        load_app_with_lifecycle(f"{MODULE}:_AppWithoutMcp", surface="asgi")


def test_factory_with_var_kwargs_passes_all_provided() -> None:
    ctx = LifecycleContext(
        mode="staging",
        project_root="/app",
        workspace_path="/app/workspace",
        database_path="/app/data/db.sqlite",
        cache_dir="/app/cache",
        service_home="/app/service",
        runtime_origin="http://localhost:3000",
    )
    result = load_app_with_lifecycle(f"{MODULE}:_factory_var_kwargs", context=ctx)
    assert result == {
        "mode": "staging",
        "project_root": "/app",
        "workspace_path": "/app/workspace",
        "database_path": "/app/data/db.sqlite",
        "cache_dir": "/app/cache",
        "service_home": "/app/service",
        "runtime_origin": "http://localhost:3000",
    }


@pytest.mark.parametrize(
    "attribute,expected",
    [
        ("_asgi_instance", _asgi_instance),
        ("_asgi_function", _asgi_function),
    ],
)
def test_asgi_application_is_not_called_as_a_factory(attribute: str, expected: Any) -> None:
    assert load_app_with_lifecycle(f"{MODULE}:{attribute}") is expected


def test_starlette_application_is_not_called_as_a_factory() -> None:
    from starlette.applications import Starlette

    application = Starlette()

    assert is_application_factory(application) is False


@pytest.mark.parametrize(
    "application",
    [
        functools.partial(_asgi_function),
        _sync_asgi_wrapper,
        _asgi_with_option,
    ],
    ids=["partial", "sync-wrapper", "optional-argument"],
)
def test_asgi_shapes_are_not_factories(application: Any) -> None:
    assert is_application_factory(application) is False


def test_factory_with_three_lifecycle_arguments_stays_a_factory() -> None:
    def factory(mode: str, project_root: str, cache_dir: str) -> str:
        return mode

    assert is_application_factory(factory) is True


def test_working_directory_cannot_replace_an_installed_module(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "email.py").write_text("application = 'shadow'\n")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("sys.path", [item for item in sys.path if item not in ("", ".")])
    monkeypatch.delitem(sys.modules, "email", raising=False)

    assert load_app_with_lifecycle("email:__name__") == "email"
    assert not hasattr(sys.modules["email"], "application")


def test_application_factory_detection() -> None:
    assert is_application_factory(_factory_no_args) is True
    assert is_application_factory(_factory_required_arg) is True
    assert is_application_factory(_AppWithAppAndOutputs) is False
    assert is_application_factory("not callable") is False


def test_load_finds_a_module_in_the_working_directory(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "cwd_application_module.py").write_text("application = object()\n")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("sys.path", [item for item in sys.path if item not in ("", ".")])

    assert load_app_with_lifecycle("cwd_application_module:application") is not None
