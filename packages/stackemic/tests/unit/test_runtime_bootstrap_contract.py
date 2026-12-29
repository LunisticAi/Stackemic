from __future__ import annotations

import importlib
import json
import sys
import time
from pathlib import Path
from types import SimpleNamespace

from stackemic import GET, BaseModel, Stack, Stackemic
from stackemic.adapters.sdk import RuntimeToolsConfig
from stackemic.adapters.starlette import StarletteAdapter
from stackemic.adapters.webmcp import WebMCPAdapter
from stackemic.runtime.codegen.catalog import runtime_registry as runtime_registry_module
from stackemic.runtime.codegen.catalog.cache import get_project_cache_dir_by_key
from stackemic.runtime.internal import devtools as runtime_tools
from stackemic.runtime.internal import identity as runtime_identity_module
from stackemic.tooling.testing.helpers import LifespanTestClient as TestClient
from stackemic.tooling.testing.helpers import testing_database_for


def test_runtime_bootstrap_none_keeps_disabled_in_ci(tmp_path, monkeypatch):
    class Item(Stack(BaseModel)):
        __tablename__ = "disabled_items"

        def list(self):
            return []

    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("CI", "1")
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    monkeypatch.delenv("STACKEMIC_ENV", raising=False)
    monkeypatch.delenv("ENV", raising=False)
    monkeypatch.delenv("APP_ENV", raising=False)
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)

    app = Stackemic("runtime-disabled", stacks=[Item], database=testing_database_for([Item]))
    assert app.runtime_project_ref is not None


def test_runtime_bootstrap_dev_tools_creates_runtime_cache_path(tmp_path, monkeypatch):
    class Item(Stack(BaseModel)):
        __tablename__ = "enabled_items"

        def list(self):
            return []

    cache_root = tmp_path / "cache"
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(cache_root))
    monkeypatch.setenv("STACKEMIC_BASE_URL", "/api")

    app = Stackemic(
        "runtime-enabled",
        stacks=[Item],
        database=testing_database_for([Item]),
        runtime_tools="dev",
    )
    with TestClient(app.app):
        pass
    assert app.runtime_project_ref is not None
    project_dir = get_project_cache_dir_by_key(app.runtime_project_ref.key)
    assert (project_dir / "stackemic.artifacts.json").exists()


def test_runtime_bootstrap_projects_explicit_webmcp_surface(tmp_path, monkeypatch):
    class Item(Stack(BaseModel)):
        __tablename__ = "webmcp_items"

        @GET
        def list(self):
            return []

        @GET
        def hidden(self):
            return []

    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(tmp_path / "cache"))
    app = Stackemic(
        "runtime-webmcp",
        stacks=[Item],
        database=testing_database_for([Item]),
        adapters=[StarletteAdapter(), WebMCPAdapter()],
        runtime_tools="dev",
    )

    app.webmcp.surface("public", endpoints=["Item.list"])
    with TestClient(app.app):
        pass

    project_dir = get_project_cache_dir_by_key(app.runtime_project_ref.key)
    artifacts = json.loads((project_dir / "stackemic.artifacts.json").read_text(encoding="utf-8"))
    tools = artifacts["client_surfaces"]["webmcp"]["surfaces"]["public"]["tools"]
    assert tools, {
        "routes": [
            (route.id, route.owner, route.method_name) for route in app.config.iter_routes()
        ],
        "endpoints": sorted(artifacts["endpoints"]),
    }
    assert [tool["name"] for tool in tools] == ["Item.list"]
    assert tools[0]["endpoint_id"] in artifacts["endpoints"]


def test_runtime_bootstrap_cold_import_resolves_client_artifact_service(tmp_path, monkeypatch):
    class Item(Stack(BaseModel)):
        __tablename__ = "cold_boot_items"

        def list(self):
            return []

    cache_root = tmp_path / "cache"
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(cache_root))
    monkeypatch.setenv("STACKEMIC_BASE_URL", "/api")
    sys.modules.pop("stackemic.runtime.codegen.artifacts.client_generation.artifact_service", None)

    app = Stackemic(
        "runtime-cold-import",
        stacks=[Item],
        database=testing_database_for([Item]),
        runtime_tools="dev",
    )
    with TestClient(app.app):
        pass

    artifact_service = importlib.import_module(
        "stackemic.runtime.codegen.artifacts.client_generation.artifact_service"
    )
    assert hasattr(artifact_service, "build_openapi_payload")
    assert app.runtime_project_ref is not None
    project_dir = get_project_cache_dir_by_key(app.runtime_project_ref.key)
    assert (project_dir / "stackemic.artifacts.json").exists()


def test_runtime_bootstrap_explicit_dev_enables_plain_local_boot(tmp_path, monkeypatch):
    class Item(Stack(BaseModel)):
        __tablename__ = "local_items"

        def list(self):
            return []

    cache_root = tmp_path / "cache"
    cache_root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(cache_root))
    monkeypatch.setenv("STACKEMIC_BASE_URL", "/api")
    monkeypatch.delenv("STACKEMIC_ENV", raising=False)
    monkeypatch.delenv("ENV", raising=False)
    monkeypatch.delenv("APP_ENV", raising=False)
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)

    app = Stackemic(
        "runtime-local",
        stacks=[Item],
        database=testing_database_for([Item]),
        mode="dev",
    )
    with TestClient(app.app):
        pass

    assert app.mode == "dev"
    assert app.runtime_tools.devtools is True
    assert app.runtime_project_ref is not None
    project_dir = get_project_cache_dir_by_key(app.runtime_project_ref.key)
    assert (project_dir / "stackemic.artifacts.json").exists()


def test_runtime_bootstrap_ci_auto_does_not_create_runtime_cache(tmp_path, monkeypatch):
    class Item(Stack(BaseModel)):
        __tablename__ = "local_disabled_items"

        def list(self):
            return []

    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.delenv("STACKEMIC_ENV", raising=False)
    monkeypatch.delenv("ENV", raising=False)
    monkeypatch.delenv("APP_ENV", raising=False)
    monkeypatch.setenv("CI", "1")
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)

    app = Stackemic(
        "runtime-local-disabled",
        stacks=[Item],
        database=testing_database_for([Item]),
    )

    assert app.mode == "prod"
    assert app.runtime_tools.devtools is False
    assert app.runtime_project_ref is not None
    project_dir = get_project_cache_dir_by_key(app.runtime_project_ref.key)
    assert not (project_dir / "stackemic.artifacts.json").exists()


def test_runtime_bootstrap_forced_dev_tools_profile_in_prod_creates_runtime_cache(
    tmp_path, monkeypatch
):
    class Item(Stack(BaseModel)):
        __tablename__ = "prod_forced_devtools_items"

        def list(self):
            return []

    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(tmp_path / "cache"))

    app = Stackemic(
        "runtime-prod-forced-dev",
        stacks=[Item],
        database=testing_database_for([Item]),
        mode="prod",
        runtime_tools="dev",
    )

    assert app.mode == "prod"
    assert app.runtime_tools.devtools is True
    assert app.runtime_project_ref is not None


def test_runtime_bootstrap_forced_prod_tools_profile_in_dev_skips_runtime_cache(
    tmp_path, monkeypatch
):
    class Item(Stack(BaseModel)):
        __tablename__ = "dev_forced_prodtools_items"

        def list(self):
            return []

    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(tmp_path / "cache"))

    app = Stackemic(
        "runtime-dev-forced-prod",
        stacks=[Item],
        database=testing_database_for([Item]),
        mode="dev",
        runtime_tools="prod",
    )

    assert app.mode == "dev"
    assert app.runtime_tools.devtools is False
    assert app.runtime_project_ref is not None
    project_dir = get_project_cache_dir_by_key(app.runtime_project_ref.key)
    assert not (project_dir / "stackemic.artifacts.json").exists()


def test_runtime_bootstrap_uses_explicit_project_root_for_runtime_cache(tmp_path, monkeypatch):
    class Item(Stack(BaseModel)):
        __tablename__ = "explicit_root_items"

        def list(self):
            return []

    cache_root = tmp_path / "cache"
    explicit_root = tmp_path / "demo-app"
    explicit_root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(cache_root))

    app = Stackemic(
        "runtime-explicit-root",
        stacks=[Item],
        database=testing_database_for([Item]),
        runtime_tools="dev",
        project_root=explicit_root,
    )

    assert app.project_root == explicit_root.resolve()
    assert app.runtime_project_ref is not None
    assert app.runtime_project_ref.project_root == explicit_root.resolve()


def test_runtime_bootstrap_explicit_project_key_overrides_derived_key(tmp_path, monkeypatch):
    class Item(Stack(BaseModel)):
        __tablename__ = "explicit_project_key_items"

        def list(self):
            return []

    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(tmp_path / "cache"))
    app = Stackemic(
        "runtime-explicit-key",
        stacks=[Item],
        database=testing_database_for([Item]),
        runtime_tools="dev",
    )
    with TestClient(app.app):
        pass

    assert app.runtime_project_ref is not None
    assert app.runtime_project_ref.key == "runtime-explicit-key"
    project_dir = get_project_cache_dir_by_key("runtime-explicit-key")
    assert (project_dir / "stackemic.artifacts.json").exists()


def test_runtime_bootstrap_infers_project_root_for_devtools(tmp_path, monkeypatch):
    class Item(Stack(BaseModel)):
        __tablename__ = "callsite_root_items"

        def list(self):
            return []

    cache_root = tmp_path / "cache"
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(cache_root))
    app = Stackemic(
        "runtime-callsite-root",
        stacks=[Item],
        database=testing_database_for([Item]),
        runtime_tools="dev",
    )
    assert app.project_root is not None
    assert app.runtime_project_ref is not None
    assert app.runtime_project_ref.project_root == app.project_root


def test_runtime_registration_retry_initializes_lock_without_type_error(monkeypatch):
    started: list[tuple[str, bool]] = []

    def fake_thread(_target, *, name: str, daemon: bool = True):
        return SimpleNamespace(start=lambda: started.append((name, daemon)))

    monkeypatch.setattr(runtime_tools, "isolated_thread", fake_thread)

    instance = SimpleNamespace(
        runtime_project_ref=SimpleNamespace(key="runtime-project"),
        runtime_tools=RuntimeToolsConfig(devtools=True),
    )

    runtime_tools.schedule_runtime_registration_retry(instance)

    lock = getattr(instance, "_runtime_registration_retry_lock")
    assert hasattr(lock, "acquire")
    assert hasattr(lock, "release")
    assert started == [("stackemic-runtime-registration", True)]


def _listen_on(monkeypatch, *addresses: tuple[str, int]) -> None:
    monkeypatch.setattr(
        runtime_identity_module,
        "_iter_process_listener_addresses",
        lambda: iter(addresses),
    )


def test_runtime_registration_retry_ends_with_the_application(tmp_path, monkeypatch):
    """A stopped application never registers itself, also when its address appears later."""

    class Item(Stack(BaseModel)):
        __tablename__ = "retry_end_items"

    attempts: list[str] = []

    def _no_address_yet(instance) -> bool:
        attempts.append(instance.name)
        return False

    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setattr(runtime_tools, "register_runtime_instance", _no_address_yet)
    app = Stackemic(
        "runtime-retry-end",
        stacks=[Item],
        database=testing_database_for([Item]),
        adapters=[StarletteAdapter()],
        runtime_tools="dev",
    )
    with TestClient(app.app):
        assert app._runtime_registration_retry_active

    deadline = time.monotonic() + 30
    while app._runtime_registration_retry_active and time.monotonic() < deadline:
        time.sleep(0.01)
    assert not app._runtime_registration_retry_active
    # The retry makes 40 attempts in four seconds when nothing ends it.
    assert len(attempts) < 40


def test_runtime_registration_uses_env_origin_when_instance_origin_missing(monkeypatch):
    captured: dict[str, object] = {}

    def _capture_register(**kwargs):
        captured.update(kwargs)

    monkeypatch.setenv("STACKEMIC_DEVTOOLS_ORIGIN", "http://localhost:8765")
    monkeypatch.setattr(runtime_registry_module, "register_runtime_instance", _capture_register)
    _listen_on(monkeypatch, ("127.0.0.1", 8765))

    instance = SimpleNamespace(
        name="runtime-env-origin",
        runtime_origin=None,
        runtime_project_ref=SimpleNamespace(
            key="runtime-env-key", project_root=Path("/tmp/runtime-env")
        ),
        runtime_tools=RuntimeToolsConfig(devtools=True),
    )

    assert runtime_tools.register_runtime_instance(instance) is True
    assert captured["origin"] == "http://localhost:8765"
    assert captured["project_key"] == "runtime-env-key"


def test_runtime_registration_uses_detected_origin_fallback(monkeypatch):
    captured: dict[str, object] = {}

    def _capture_register(**kwargs):
        captured.update(kwargs)

    monkeypatch.delenv("STACKEMIC_DEVTOOLS_ORIGIN", raising=False)
    monkeypatch.setattr(runtime_registry_module, "register_runtime_instance", _capture_register)
    monkeypatch.setattr(
        runtime_identity_module,
        "detect_process_loopback_origin",
        lambda: "http://127.0.0.1:9876",
    )
    _listen_on(monkeypatch, ("127.0.0.1", 9876))

    instance = SimpleNamespace(
        name="runtime-detected-origin",
        runtime_origin=None,
        runtime_project_ref=SimpleNamespace(
            key="runtime-detected-key", project_root=Path("/tmp/runtime-detected")
        ),
        runtime_tools=RuntimeToolsConfig(devtools=True),
    )

    assert runtime_tools.register_runtime_instance(instance) is True
    assert captured["origin"] == "http://127.0.0.1:9876"
    assert captured["project_key"] == "runtime-detected-key"


def test_runtime_registration_forwards_database_url(monkeypatch):
    captured: dict[str, object] = {}

    def _capture_register(**kwargs):
        captured.update(kwargs)

    monkeypatch.setenv("STACKEMIC_DEVTOOLS_ORIGIN", "http://localhost:7001")
    monkeypatch.setattr(runtime_registry_module, "register_runtime_instance", _capture_register)
    _listen_on(monkeypatch, ("127.0.0.1", 7001))

    instance = SimpleNamespace(
        name="runtime-db-url-forward",
        runtime_origin=None,
        database_url="sqlite:///tmp/forwarded.db",
        runtime_project_ref=SimpleNamespace(
            key="runtime-db-url-key", project_root=Path("/tmp/runtime-db-url")
        ),
        runtime_tools=RuntimeToolsConfig(devtools=True),
    )

    assert runtime_tools.register_runtime_instance(instance) is True
    assert captured["db_url"] == "sqlite:///tmp/forwarded.db"
