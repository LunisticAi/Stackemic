from __future__ import annotations

from pathlib import Path
from typing import Any

from stackemic import Stackemic
from stackemic.adapters.starlette import StarletteAdapter
from stackemic.runtime.codegen.catalog.cache import get_project_cache_dir_by_key
from stackemic.tooling.testing.helpers import LifespanTestClient, testing_database_for

from tools.optional_test_requirements import built_client_file

_WORKSPACE_ROOT = Path(__file__).resolve().parents[4]


def built_browser_client() -> Path:
    """Return the built browser entry of the TypeScript client, or skip without a build."""

    return built_client_file(_WORKSPACE_ROOT / "packages/clients/typescript/dist/browser.js")


def make_public_app(name: str, *, stacks, **kwargs: Any) -> Stackemic:
    kwargs.setdefault("policy_defaults", {"auth": {"enabled": False}})
    kwargs.setdefault("auth_policy", lambda spec, request, config: None)
    runtime_tools = kwargs.pop("runtime_tools", "dev")
    kwargs.setdefault("runtime_tools", runtime_tools)
    kwargs.setdefault("project_root", Path.cwd().resolve())
    kwargs.setdefault("database", testing_database_for(stacks))
    kwargs.setdefault("adapters", [StarletteAdapter()])
    return Stackemic(name, stacks=stacks, **kwargs)


def runtime_cache_dir(app: Stackemic) -> Path:
    runtime_ref = getattr(app, "runtime_project_ref", None)
    key = getattr(runtime_ref, "key", None)
    if not isinstance(key, str) or not key:
        raise AssertionError("runtime project reference key is not initialized")
    return get_project_cache_dir_by_key(key)


def runtime_artifacts_path(app: Stackemic) -> Path:
    return runtime_cache_dir(app) / "stackemic.artifacts.json"


def materialize_runtime_artifacts(app: Stackemic) -> Path:
    with LifespanTestClient(app.app):
        pass
    path = runtime_artifacts_path(app)
    if not path.is_file():
        raise AssertionError(f"runtime artifacts were not generated at {path}")
    return path
