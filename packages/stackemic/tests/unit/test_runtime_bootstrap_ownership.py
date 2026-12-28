from __future__ import annotations

import pytest
from stackemic import Stack
from stackemic.runtime.boot.bootstrap.state import RuntimeState
from stackemic.runtime.plugins.runtime_state import configure_plugin_runtime_state


def test_bootstrap_state_defaults() -> None:
    state = RuntimeState()
    assert state.database_runtime is None
    assert state.resolved_plugins == []
    assert state.resolved_model_plugins == {}
    assert state.factory_manifest == []
    assert state.artefact_catalog is None
    assert state.scoped_runtime_plugins == []
    assert state.persisted_models == ()
    assert state.status == "assembling"
    assert state.startup_error is None
    assert state.startup_io_complete is False
    assert state.lifespan_active is False


def test_plugin_runtime_state_has_no_middleware_logic() -> None:
    source = configure_plugin_runtime_state.__module__
    assert "plugins/runtime_state" in source or "plugins.runtime_state" in source


def test_middleware_normalization_has_no_plugin_runtime_imports() -> None:
    import inspect

    import stackemic.runtime.http.normalization as mw

    source = inspect.getsource(mw)
    assert "context_services" not in source
    assert "PluginManager" not in source
    assert "BackgroundAPI" not in source
    assert "EventsAPI" not in source
    assert "AuditAPI" not in source
    assert "default_app_plugins" not in source


def test_plugin_runtime_state_has_no_middleware_normalization_logic() -> None:
    import inspect

    import stackemic.runtime.plugins.runtime_state as rs

    source = inspect.getsource(rs)
    assert "RequestIdMiddleware" not in source
    assert "RequestLoggingMiddleware" not in source


def test_bootstrap_modules_are_independent() -> None:
    from stackemic.runtime.boot import assemble as _assemble
    from stackemic.runtime.boot.bootstrap import options as _opts
    from stackemic.runtime.boot.bootstrap import plugins as _plugs
    from stackemic.runtime.boot.bootstrap import stacks as _stks

    assert hasattr(_opts, "init_database_and_options")
    assert hasattr(_plugs, "init_plugins")
    assert hasattr(_stks, "init_stacks")
    assert hasattr(_assemble, "finalize_bootstrap_assembly")
    assert hasattr(RuntimeState, "database_runtime")


def test_stackemic_initialization_orchestrates_phases(tmp_path, monkeypatch) -> None:
    from stackemic import GET, BaseModel, Stackemic
    from stackemic.databases import SQLite

    class Item(BaseModel):
        __tablename__ = "ownership_items"

        @GET("")
        def list(self) -> list[object]:
            return []

    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("CI", "1")
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)

    app = Stackemic(
        "ownership-test",
        stacks=[Stack(Item)],
        database=SQLite(str(tmp_path / "ownership.db")),
        mode="dev",
        schema_management={"mode": "bootstrap"},
    )
    assert app.name == "ownership-test"
    assert app._stacks
    assert app.config is not None
    assert app.app is not None
    assert app.runtime_state.status == "assembled"


@pytest.mark.asyncio
async def test_constructor_defers_schema_seed_and_devtools_io_to_lifespan(
    tmp_path,
    monkeypatch,
) -> None:
    from stackemic import GET, BaseModel, Stackemic
    from stackemic.databases import SQLite
    from stackemic.runtime.boot import assemble
    from stackemic.runtime.boot.app import lifespan as app_lifespan

    calls: list[str] = []

    class Item(BaseModel):
        __tablename__ = "deferred_startup_items"

        @GET("")
        def list(self) -> list[object]:
            return []

    monkeypatch.setattr(
        assemble,
        "initialize_managed_schema_if_needed",
        lambda _instance: calls.append("schema"),
    )
    monkeypatch.setattr(
        assemble,
        "initialize_runtime_tools",
        lambda _instance: calls.append("devtools"),
    )
    monkeypatch.setattr(
        Stackemic,
        "apply_seeds",
        lambda _self, **_kwargs: calls.append("seeds"),
    )
    monkeypatch.setattr(app_lifespan, "register_runtime_instance", lambda _instance: True)

    runtime = Stackemic(
        "deferred-startup",
        stacks=[Stack(Item)],
        database=SQLite(str(tmp_path / "deferred.db")),
        mode="dev",
        runtime_tools="dev",
        schema_management={"mode": "bootstrap"},
        seeds={Item: [{"id": "seed"}]},
        seed_on_startup=True,
        policy_defaults={"auth": {"enabled": False}},
    )

    assert calls == []
    assert runtime.app is not None
    assert runtime.config is not None
    assert runtime.outputs
    assert runtime.runtime_state.status == "assembled"
    assert runtime.runtime_state.config is runtime.config
    assert runtime.runtime_state.outputs is runtime.outputs

    import httpx

    route_path = next(iter(runtime.config.iter_routes())).path
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=runtime.app),
        base_url="http://testserver",
    ) as client:
        response = await client.get(route_path)
    assert response.status_code == 503
    assert response.headers["retry-after"] == "1"

    async with runtime.app.router.lifespan_context(runtime.app):
        assert runtime.runtime_state.status == "ready"
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=runtime.app),
            base_url="http://testserver",
        ) as client:
            response = await client.get(route_path)
        assert response.status_code == 200

    assert calls == ["schema", "seeds", "devtools"]

    async with runtime.app.router.lifespan_context(runtime.app):
        pass

    assert calls == ["schema", "seeds", "devtools"]


@pytest.mark.asyncio
async def test_startup_failure_is_sticky_and_blocks_later_phases(tmp_path, monkeypatch) -> None:
    from stackemic import GET, BaseModel, Stackemic
    from stackemic.databases import SQLite
    from stackemic.runtime.boot import assemble

    calls: list[str] = []

    class Item(BaseModel):
        __tablename__ = "failed_startup_items"

        @GET("")
        def list(self) -> list[object]:
            return []

    def fail_schema(_instance) -> None:
        calls.append("schema")
        raise RuntimeError("schema failed")

    monkeypatch.setattr(assemble, "initialize_managed_schema_if_needed", fail_schema)
    monkeypatch.setattr(
        assemble,
        "initialize_runtime_tools",
        lambda _instance: calls.append("devtools"),
    )

    runtime = Stackemic(
        "failed-startup",
        stacks=[Stack(Item)],
        database=SQLite(str(tmp_path / "failed.db")),
        mode="dev",
        runtime_tools="prod",
        schema_management={"mode": "bootstrap"},
    )

    for _ in range(2):
        with pytest.raises(RuntimeError, match="schema failed"):
            async with runtime.app.router.lifespan_context(runtime.app):
                pass

    assert calls == ["schema"]
    assert runtime.runtime_state.status == "failed"
    assert isinstance(runtime.runtime_state.startup_error, RuntimeError)


@pytest.mark.asyncio
async def test_full_lifespan_startup_failure_is_sticky(tmp_path, monkeypatch) -> None:
    from stackemic import GET, BaseModel, Stackemic
    from stackemic.databases import SQLite

    class Item(BaseModel):
        __tablename__ = "failed_managed_startup_items"

        @GET("")
        def list(self) -> list[object]:
            return []

    database_path = tmp_path / "failed-managed.db"
    runtime = Stackemic(
        "failed-managed-startup",
        stacks=[Stack(Item)],
        database=SQLite(str(database_path)),
        mode="dev",
        project_root=tmp_path,
        schema_management={"mode": "bootstrap"},
    )
    calls: list[str] = []

    async def fail_managed_startup() -> None:
        calls.append("managed")
        raise RuntimeError("managed startup failed")

    monkeypatch.setattr(runtime._managed_execution, "start", fail_managed_startup)

    for _ in range(2):
        with pytest.raises(RuntimeError, match="managed startup failed"):
            async with runtime.app.router.lifespan_context(runtime.app):
                pass

    assert calls == ["managed"]
    assert runtime.runtime_state.status == "failed"
    assert runtime.runtime_state.startup_io_complete is True
    database_path.unlink()


@pytest.mark.asyncio
async def test_startup_failure_after_job_task_creation_stops_workers(tmp_path, monkeypatch) -> None:
    import asyncio

    from stackemic import GET, BaseModel, JobRuntimeState, JobsConfig, Stackemic
    from stackemic.databases import SQLite

    class Item(BaseModel):
        __tablename__ = "failed_after_jobs_start_items"

        @GET("")
        def list(self) -> list[object]:
            return []

    runtime = Stackemic(
        "failed-after-jobs-start",
        stacks=[Stack(Item)],
        database=SQLite(str(tmp_path / "failed-after-jobs-start.db")),
        jobs=JobsConfig(poll_interval_seconds=0.01),
        mode="dev",
        project_root=tmp_path,
        schema_management={"mode": "bootstrap"},
    )

    async def fail_router_startup() -> None:
        while runtime.jobs.state is not JobRuntimeState.RUNNING:
            await asyncio.sleep(0)
        raise RuntimeError("router startup failed")

    monkeypatch.setattr(runtime.app.router, "startup", fail_router_startup, raising=False)

    async def start() -> None:
        async with runtime.app.router.lifespan_context(runtime.app):
            pass

    with pytest.raises(RuntimeError, match="router startup failed"):
        await asyncio.wait_for(start(), timeout=1.0)

    assert runtime.runtime_state.status == "failed"
    assert runtime.jobs.state is JobRuntimeState.STOPPED
    assert runtime.jobs._claimer is None and not runtime.jobs._executions


@pytest.mark.asyncio
async def test_overlapping_lifespans_fail_without_deadlock(tmp_path) -> None:
    from stackemic import GET, BaseModel, Stackemic
    from stackemic.databases import SQLite

    class Item(BaseModel):
        __tablename__ = "overlapping_lifespan_items"

        @GET("")
        def list(self) -> list[object]:
            return []

    runtime = Stackemic(
        "overlapping-lifespan",
        stacks=[Stack(Item)],
        database=SQLite(str(tmp_path / "overlapping.db")),
        mode="dev",
        project_root=tmp_path,
        schema_management={"mode": "bootstrap"},
    )
    first = runtime.app.router.lifespan_context(runtime.app)
    await first.__aenter__()
    try:
        second = runtime.app.router.lifespan_context(runtime.app)
        with pytest.raises(RuntimeError, match="lifespan is already active"):
            await second.__aenter__()
    finally:
        await first.__aexit__(None, None, None)

    assert runtime.runtime_state.status == "assembled"
    assert runtime.runtime_state.lifespan_active is False


def test_removed_middleware_normalization_signature(tmp_path, monkeypatch) -> None:
    import inspect

    from stackemic.runtime.http.normalization import bootstrap_middleware_state

    sig = inspect.signature(bootstrap_middleware_state)
    param_names = list(sig.parameters.keys())
    assert "middlewares" in param_names
    assert "resolved_plugins" not in param_names
    assert "scoped_runtime_plugins" not in param_names
    assert "policy_plugins" not in param_names
    assert "request_logging" not in param_names


def test_plugin_runtime_state_signature(tmp_path, monkeypatch) -> None:
    import inspect

    from stackemic.runtime.plugins.runtime_state import configure_plugin_runtime_state

    sig = inspect.signature(configure_plugin_runtime_state)
    param_names = list(sig.parameters.keys())
    assert "resolved_plugins" in param_names
    assert "scoped_runtime_plugins" in param_names
    assert "policy_plugins" in param_names
    assert "request_logging" in param_names
    assert "max_body_bytes" in param_names


@pytest.mark.asyncio
async def test_lifespan_releases_sqlite_file_and_supports_restart(tmp_path) -> None:
    import httpx
    from stackemic import GET, BaseModel, Session, Stack, Stackemic
    from stackemic.databases import SQLite

    class Item(Stack(BaseModel)):
        __tablename__ = "lifespan_database_items"

        @GET("")
        def list(self) -> list[Item]:
            return Session.query(Item).all()

    database_path = tmp_path / "lifespan.db"
    runtime = Stackemic(
        "lifespan-database",
        stacks=[Item],
        database=SQLite(str(database_path)),
        mode="dev",
        project_root=tmp_path,
        schema_management={"mode": "bootstrap"},
        policy_defaults={"auth": {"enabled": False}},
    )
    route_path = next(iter(runtime.config.iter_routes())).path

    async def request() -> None:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=runtime.app),
            base_url="http://testserver",
        ) as client:
            response = await client.get(route_path)
        assert response.status_code == 200

    async with runtime.app.router.lifespan_context(runtime.app):
        await request()

    payload = database_path.read_bytes()
    database_path.unlink()
    database_path.write_bytes(payload)

    async with runtime.app.router.lifespan_context(runtime.app):
        await request()


@pytest.mark.asyncio
async def test_runtime_registers_for_dev_discovery_only_after_it_is_ready(
    tmp_path,
    monkeypatch,
) -> None:
    from stackemic import GET, BaseModel, Stackemic
    from stackemic.databases import SQLite
    from stackemic.runtime.boot.app import lifespan as app_lifespan

    seen: list[tuple[str, str]] = []
    runtime: Stackemic | None = None

    def _register(_instance: object) -> bool:
        assert runtime is not None
        seen.append(("register", runtime.runtime_state.status))
        return False

    def _schedule_retry(_instance: object) -> None:
        assert runtime is not None
        seen.append(("retry", runtime.runtime_state.status))

    monkeypatch.setattr(app_lifespan, "register_runtime_instance", _register)
    monkeypatch.setattr(app_lifespan, "schedule_runtime_registration_retry", _schedule_retry)
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(tmp_path / "cache"))

    class Item(BaseModel):
        __tablename__ = "ready_registration_items"

        @GET("")
        def list(self) -> list[object]:
            return []

    runtime = Stackemic(
        "ready-registration",
        stacks=[Stack(Item)],
        database=SQLite(str(tmp_path / "ready.db")),
        mode="dev",
        project_root=tmp_path,
        runtime_tools="dev",
        schema_management={"mode": "bootstrap"},
        policy_defaults={"auth": {"enabled": False}},
    )

    async with runtime.app.router.lifespan_context(runtime.app):
        assert seen == [("register", "ready"), ("retry", "ready")]
