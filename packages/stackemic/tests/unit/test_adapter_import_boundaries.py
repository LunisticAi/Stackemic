from __future__ import annotations

import importlib
import importlib.util
import sys
from importlib import util as importlib_util
from pathlib import Path

import pytest


def test_import_stackemic_adapters_does_not_load_optional_frameworks() -> None:
    before = {
        name
        for name in sys.modules
        if (
            name.startswith("starlette")
            or name.startswith("fastapi")
            or name.startswith("fastmcp")
            or name.startswith("stackemic.adapters.swagger")
        )
    }
    adapters = importlib.import_module("stackemic.adapters")
    after = {
        name
        for name in sys.modules
        if (
            name.startswith("starlette")
            or name.startswith("fastapi")
            or name.startswith("fastmcp")
            or name.startswith("stackemic.adapters.swagger")
        )
    }
    assert after == before
    assert not hasattr(adapters, "RouteExecutor")
    assert not hasattr(adapters, "router_for")
    assert not hasattr(adapters, "routes_from_config")
    assert not hasattr(adapters, "fastapi_router_for")


def test_starlette_adapter_import_does_not_build_app() -> None:
    before = {name for name in sys.modules if name.startswith("starlette.applications")}
    assert importlib.util.find_spec("stackemic.adapters.starlette") is not None
    assert Path("packages/adapters/starlette/src").is_dir()
    assert not Path("packages/adapters/starlette/src/stackemic").exists()

    after = {name for name in sys.modules if name.startswith("starlette.applications")}
    assert after == before


def test_core_adapter_package_split_exists() -> None:
    assert importlib_util.find_spec("stackemic.adapters.starlette") is not None
    assert importlib_util.find_spec("stackemic.adapters.fastapi") is not None
    assert importlib_util.find_spec("stackemic.adapters.fastmcp") is not None
    assert importlib_util.find_spec("stackemic.adapters.swagger") is not None

    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("stackemic_fastapi")
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("stackemic_fastmcp")
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("stackemic_starlette")
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("stackemic_swagger")
    assert Path("packages/adapters/starlette/src").is_dir()
    assert Path("packages/adapters/starlette/src/internal").is_dir()
    assert not Path("packages/adapters/starlette/src/stackemic").exists()
    assert Path("packages/stackemic/tests").is_dir()
    assert Path("packages/adapters/fastapi/pyproject.toml").exists()
    assert Path("packages/adapters/fastmcp/pyproject.toml").exists()
    assert Path("packages/adapters/swagger/pyproject.toml").exists()
    assert Path("packages/adapters/fastapi/src").is_dir()
    assert Path("packages/adapters/fastmcp/src").is_dir()
    assert Path("packages/adapters/swagger/src").is_dir()
    assert not Path("packages/adapters/fastapi/src/stackemic").exists()
    assert not Path("packages/adapters/fastmcp/src/stackemic").exists()
    assert not Path("packages/adapters/swagger/src/stackemic").exists()


def test_runtime_topology_import_does_not_pull_optional_adapter_packages() -> None:
    before = {
        name
        for name in sys.modules
        if name.startswith("stackemic.adapters.starlette")
        or name.startswith("stackemic.adapters.fastapi")
        or name.startswith("stackemic.adapters.fastmcp")
        or name.startswith("stackemic.adapters.swagger")
    }

    importlib.import_module("stackemic.runtime.devtools.topology")

    after = {
        name
        for name in sys.modules
        if name.startswith("stackemic.adapters.starlette")
        or name.startswith("stackemic.adapters.fastapi")
        or name.startswith("stackemic.adapters.fastmcp")
        or name.startswith("stackemic.adapters.swagger")
    }

    assert after == before
