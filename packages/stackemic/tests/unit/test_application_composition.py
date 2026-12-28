from __future__ import annotations

import json
from contextlib import contextmanager
from pathlib import Path

import pytest
from anyio.from_thread import start_blocking_portal
from stackemic import GET, POST, BaseModel, Session, Stack, Stackemic
from stackemic.databases import SQLite
from stackemic.plugins.sdk import PluginContribution
from stackemic.runtime.devtools.topology import build_runtime_topology
from stackemic.tooling.testing import testing_database_for
from starlette.responses import JSONResponse
from starlette.testclient import TestClient


class RootSurface(Stack(BaseModel)):
    __tablename__ = "application_root_surfaces"

    name: str

    @GET("application")
    def application(self) -> str:
        return self.app.name


class ChildSurface(Stack(BaseModel)):
    __tablename__ = "application_child_surfaces"

    name: str

    @POST
    def create(self, name):
        row = ChildSurface(name=name)
        Session.add(row)
        return row

    @GET("count")
    def count(self) -> int:
        return Session.query(ChildSurface).count()

    @GET("context")
    def context(self) -> str:
        return self.ctx.component


class RootWriter(Stack(BaseModel)):
    __tablename__ = "application_root_writers"

    name: str

    @GET("count")
    def count(self) -> int:
        return Session.query(RootWriter).count()


class ChildPlugin:
    name = "child-plugin"

    def build(self, _ctx):
        return PluginContribution(provided_capabilities=("child-capability",))


class StatefulChildPlugin:
    name = "stateful-child-plugin"

    def __init__(self) -> None:
        self.built_for: list[str] = []

    def build(self, ctx):
        self.built_for.append(ctx.app.name)

        def initialize(app, _scope) -> None:
            app.stateful_child_owner = app.name

        return PluginContribution(runtime_initializers=(initialize,))


def _runtime(name: str, *, stacks, database=None, **kwargs) -> Stackemic:
    return Stackemic(
        name,
        stacks=stacks,
        database=database or testing_database_for(stacks),
        mode="dev",
        schema_management={"mode": "bootstrap"},
        policy_defaults={"auth": {"enabled": False}},
        **kwargs,
    )


@contextmanager
def _active_runtime(app: Stackemic):
    lifespan = app.app.router.lifespan_context(app.app)
    with start_blocking_portal(backend="asyncio") as portal:
        portal.call(lifespan.__aenter__)
        try:
            yield
        finally:
            portal.call(lifespan.__aexit__, None, None, None)


def test_apps_modes_requires_one_explicit_mode_per_child() -> None:
    child = _runtime("child", stacks=[ChildSurface])

    with pytest.raises(TypeError, match="apps= expects Stackemic instances"):
        _runtime(
            "root",
            stacks=[RootSurface],
            apps=[object()],
            apps_modes={"missing": "merge"},
        )

    with pytest.raises(ValueError, match="apps_modes must define exactly one mode"):
        _runtime("root", stacks=[RootSurface], apps=[child])

    with pytest.raises(ValueError, match="Unsupported application mode 'invalid'"):
        _runtime(
            "root",
            stacks=[RootSurface],
            apps=[child],
            apps_modes={"child": "invalid"},
        )


def test_apps_reject_duplicate_names_and_unknown_mode_keys() -> None:
    first = _runtime("child", stacks=[ChildSurface])
    second = _runtime("child", stacks=[ChildSurface])

    with pytest.raises(ValueError, match="duplicate application name 'child'"):
        _runtime(
            "root",
            stacks=[RootSurface],
            apps=[first, second],
            apps_modes={"child": "preserve"},
        )

    with pytest.raises(ValueError, match="unknown applications: missing"):
        _runtime(
            "root",
            stacks=[RootSurface],
            apps=[first],
            apps_modes={"child": "preserve", "missing": "merge"},
        )

    invalid_name = _runtime("Invalid Name", stacks=[ChildSurface])
    with pytest.raises(ValueError, match="Application name must start with a lowercase letter"):
        _runtime(
            "root",
            stacks=[RootSurface],
            apps=[invalid_name],
            apps_modes={"Invalid Name": "merge"},
        )

    reserved_name = _runtime("items", stacks=[ChildSurface])
    with pytest.raises(ValueError, match="conflicts with application registry API"):
        _runtime(
            "root",
            stacks=[RootSurface],
            apps=[reserved_name],
            apps_modes={"items": "merge"},
        )


def test_merge_mode_uses_root_runtime_and_orbit_composition_path() -> None:
    child_database = testing_database_for([ChildSurface])
    root_database = testing_database_for([RootSurface, ChildSurface])
    child = _runtime(
        "child",
        stacks=[ChildSurface],
        database=child_database,
        plugins=[ChildPlugin()],
        ctx={"component": "child"},
    )
    root = _runtime(
        "root",
        stacks=[RootSurface],
        database=root_database,
        apps=[child],
        apps_modes={"child": "merge"},
    )

    assert {stack.__name__ for stack in root._stacks} == {"RootSurface", "ChildSurface"}
    assert root.apps.child.mode == "merge"
    assert root.apps.child.runtime is root
    assert root.apps.child.source is child
    assert root.apps.child.mount_path is None
    assert root.has_runtime_capability("child-capability") is False
    assert child.has_runtime_capability("child-capability") is True
    assert root.application_manifest == (
        {
            "name": "child",
            "mode": "merge",
            "mount_path": None,
            "project_key": "root",
            "source_project_key": "child",
        },
    )

    with _active_runtime(root):
        assert root.apps.child.stack(ChildSurface).context() == "child"
        root.apps.child.stack(ChildSurface).create(name="merged")
        assert root.apps.child.stack(ChildSurface).count() == 1

    with _active_runtime(child):
        assert child.stack(ChildSurface).count() == 0


def test_merge_mode_carries_child_routes_to_bound_mcp_entrypoint() -> None:
    from stackemic.adapters.fastmcp import FastMCPAdapter

    class ChildMCP(Stack(BaseModel)):
        __tablename__ = "application_child_mcp_surfaces"

        @GET("status", auth=False)
        def status(self) -> str:
            return "ok"

    child = _runtime(
        "child",
        stacks=[ChildMCP],
    )
    root = _runtime(
        "root",
        stacks=[RootSurface],
        database=testing_database_for([RootSurface, ChildMCP]),
        adapters=[FastMCPAdapter()],
        apps=[child],
        apps_modes={"child": "merge"},
    )

    child_route = next(route for route in root.config.routes if route.owner == "ChildMCP")
    root.fastmcp.server("child", endpoints={child_route.id: {}}, access="public")
    assert root.mcp.names() == ("child",)
    assert root.outputs["fastmcp"].target.metadata["servers"]["child"]["routes"] == [child_route.id]


def test_merge_mode_clones_child_plugin_runtime_state() -> None:
    plugin = StatefulChildPlugin()
    child = _runtime("child", stacks=[ChildSurface], plugins=[plugin])
    child_builds = tuple(plugin.built_for)

    root = _runtime(
        "root",
        stacks=[RootSurface],
        apps=[child],
        apps_modes={"child": "merge"},
    )

    assert root._plugin_manager.get_plugin("stateful-child-plugin") is None
    merged_plugin = root._plugin_manager.get_plugin(
        "stateful-child-plugin",
        application_id="child",
    )
    assert merged_plugin is not plugin
    assert tuple(plugin.built_for) == child_builds
    assert merged_plugin is not None
    assert merged_plugin.built_for[: len(child_builds)] == list(child_builds)
    assert merged_plugin.built_for[len(child_builds) :] == ["child"]
    assert child.stateful_child_owner == "child"
    assert not hasattr(root, "stateful_child_owner")


def test_merge_mode_keeps_child_bindings_and_applies_root_mandatory_policy() -> None:
    events: list[str] = []

    class HeaderMiddleware:
        def __init__(self, app, *, label: str) -> None:
            self.app = app
            self.label = label

        async def __call__(self, scope, receive, send) -> None:
            async def send_with_header(message) -> None:
                if message["type"] == "http.response.start":
                    headers = list(message.get("headers", ()))
                    headers.append((b"x-owner-middleware", self.label.encode()))
                    message = {**message, "headers": headers}
                await send(message)

            await self.app(scope, receive, send_with_header)

    class WrapperPlugin:
        def __init__(self, name: str) -> None:
            self.name = name

        def build(self, _ctx):
            label = self.name

            def wrapper(handler, _context):
                async def wrapped(request):
                    events.append(f"{label}:before")
                    result = await handler(request)
                    events.append(f"{label}:after")
                    return result

                return wrapped

            return PluginContribution(
                handler_wrappers=(wrapper,),
                middlewares=((HeaderMiddleware, {"label": label}),),
            )

    def child_auth(*_args) -> None:
        events.append("child:auth")

    def root_auth(*_args) -> None:
        events.append("root:auth")

    child = Stackemic(
        "child",
        stacks=[ChildSurface],
        database=testing_database_for([ChildSurface]),
        mode="dev",
        schema_management={"mode": "bootstrap"},
        policy_defaults={"auth": {"enabled": True, "required": False}},
        auth_policy=child_auth,
        plugins=[WrapperPlugin("child")],
        ctx={"component": "child"},
    )
    root = Stackemic(
        "root",
        stacks=[RootSurface],
        database=testing_database_for([RootSurface, ChildSurface]),
        mode="dev",
        schema_management={"mode": "bootstrap"},
        policy_defaults={"auth": {"enabled": True, "required": False}},
        auth_policy=root_auth,
        plugins=[WrapperPlugin("root")],
        apps=[child],
        apps_modes={"child": "merge"},
    )

    child_path = next(route.path for route in root.config.routes if route.method_name == "context")
    root_path = next(
        route.path for route in root.config.routes if route.method_name == "application"
    )
    with TestClient(root.app) as client:
        child_response = client.get(child_path)
        assert child_response.json() == "child"
        assert child_response.headers.get_list("x-owner-middleware") == ["child", "root"]
        child_events = tuple(events)
        events.clear()
        root_response = client.get(root_path)
        assert root_response.json() == "root"
        assert root_response.headers.get_list("x-owner-middleware") == ["root"]

    assert "child:auth" in child_events
    assert "root:auth" in child_events
    assert child_events[0:2] == ("root:before", "child:before")
    assert child_events[-2:] == ("child:after", "root:after")
    assert "child:before" not in events


def test_merge_mode_keeps_child_route_exception_handlers() -> None:
    class ChildFailure(Exception):
        pass

    class RaisingMiddleware:
        def __init__(self, app) -> None:
            self.app = app

        async def __call__(self, scope, receive, send) -> None:
            raise ChildFailure("child failure")

    class ExceptionPlugin:
        name = "child-exception"

        def build(self, _ctx):
            async def handle(_request, exc):
                return JSONResponse({"owner": "child", "error": str(exc)}, status_code=418)

            return PluginContribution(
                middlewares=((RaisingMiddleware, {}),),
                exception_handlers=({ChildFailure: handle},),
            )

    child = _runtime("child", stacks=[ChildSurface], plugins=[ExceptionPlugin()])
    root = _runtime(
        "root",
        stacks=[RootSurface],
        apps=[child],
        apps_modes={"child": "merge"},
    )
    child_path = next(route.path for route in root.config.routes if route.method_name == "context")
    root_path = next(
        route.path for route in root.config.routes if route.method_name == "application"
    )

    with TestClient(root.app) as client:
        response = client.get(child_path)
        assert response.status_code == 418
        assert response.json() == {"owner": "child", "error": "child failure"}
        assert client.get(root_path).json() == "root"


def test_preserve_mode_mounts_child_runtime_and_keeps_its_database() -> None:
    child = _runtime(
        "child",
        stacks=[ChildSurface],
        ctx={"component": "preserved"},
    )
    root = _runtime(
        "root",
        stacks=[RootSurface],
        apps=[child],
        apps_modes={"child": "preserve"},
    )

    assert {stack.__name__ for stack in root._stacks} == {"RootSurface"}
    assert root.apps.child.mode == "preserve"
    assert root.apps.child.runtime is child
    assert root.apps.child.mount_path == "/apps/child"
    assert root.apps.child.database_url == child.database_url

    child_count_path = next(
        route.path for route in child.config.routes if route.method_name == "count"
    )
    with TestClient(root.app) as client:
        assert root.runtime_state.status == "ready"
        assert child.runtime_state.status == "ready"
        response = client.get(f"/apps/child{child_count_path}")
        assert response.status_code == 200
        assert response.json() == 0
        root.apps.child.stack(ChildSurface).create(name="preserved")
        assert root.apps.child.stack(ChildSurface).count() == 1

    assert child.runtime_state.status == "assembled"


def test_preserve_mode_requires_distinct_project_identity() -> None:
    child = _runtime("root", stacks=[ChildSurface])

    with pytest.raises(ValueError, match="project_key distinct from its parent"):
        _runtime(
            "root",
            stacks=[RootSurface],
            apps=[child],
            apps_modes={"root": "preserve"},
        )


def test_a_merged_application_cannot_mount_a_preserve_child() -> None:
    leaf = _runtime("leaf", stacks=[ChildSurface])
    middle = _runtime("middle", stacks=[RootWriter], apps=[leaf], apps_modes={"leaf": "preserve"})

    with pytest.raises(ValueError, match="'middle'.*merge.*'leaf'.*preserve"):
        _runtime("root", stacks=[RootSurface], apps=[middle], apps_modes={"middle": "merge"})


def _file_runtime(root: Path, name: str, database: str, **options):
    (root / name).mkdir(exist_ok=True)
    return Stackemic(
        name,
        stacks=[ChildSurface] if "apps" not in options else [RootSurface],
        database=SQLite(str(root / database)),
        mode="dev",
        schema_management={"mode": "bootstrap"},
        project_root=root / name,
        **options,
    )


def test_two_applications_of_one_process_cannot_share_a_database_file(tmp_path: Path) -> None:
    child = _file_runtime(tmp_path, "child", "shared.db")

    with pytest.raises(ValueError, match="'child' and 'root'.*shared.db"):
        _file_runtime(tmp_path, "root", "shared.db", apps=[child], apps_modes={"child": "preserve"})

    # A merged child runs on the database of the root, so its own file is not opened.
    merged = _file_runtime(tmp_path, "child", "shared.db")
    _file_runtime(tmp_path, "root", "shared.db", apps=[merged], apps_modes={"child": "merge"})


def test_merge_mode_reserves_apps_context_namespace() -> None:
    child = _runtime("child", stacks=[ChildSurface])

    with pytest.raises(ValueError, match="reserved 'apps' key"):
        _runtime(
            "root",
            stacks=[RootSurface],
            apps=[child],
            apps_modes={"child": "merge"},
            ctx={"apps": {}},
        )


def test_apps_can_be_the_only_root_composition_input() -> None:
    child = _runtime("child", stacks=[ChildSurface])
    root = Stackemic(
        "root",
        apps=[child],
        apps_modes={"child": "preserve"},
        database=testing_database_for([]),
        mode="dev",
        schema_management={"mode": "bootstrap"},
        policy_defaults={"auth": {"enabled": False}},
    )

    with _active_runtime(root):
        assert root.apps.child.stack(ChildSurface).count() == 0

    merged_child = _runtime("merged", stacks=[ChildSurface])
    merged_root = Stackemic(
        "merged-root",
        apps=[merged_child],
        apps_modes={"merged": "merge"},
        database=testing_database_for([ChildSurface]),
        mode="dev",
        schema_management={"mode": "bootstrap"},
        policy_defaults={"auth": {"enabled": False}},
    )

    with _active_runtime(merged_root):
        assert merged_root.apps.merged.stack(ChildSurface).count() == 0


def test_mixed_modes_and_endpoint_context_use_app_scoped_dispatch() -> None:
    merged = _runtime(
        "merged",
        stacks=[ChildSurface],
        ctx={"component": "merged"},
    )

    class PreservedSurface(Stack(BaseModel)):
        __tablename__ = "application_preserved_surfaces"

        @GET("application")
        def application(self) -> str:
            return self.app.name

    preserved = _runtime("preserved", stacks=[PreservedSurface])

    class AppCaller(Stack(BaseModel)):
        @GET("preserved")
        def preserved(self) -> str:
            return self.apps.preserved.stack(PreservedSurface).application()

    root = _runtime(
        "root",
        stacks=[AppCaller],
        database=testing_database_for([AppCaller, ChildSurface]),
        apps=[merged, preserved],
        apps_modes={"merged": "merge", "preserved": "preserve"},
    )

    with _active_runtime(root):
        assert root.stack(AppCaller).preserved() == "preserved"
        assert root.apps.merged.stack(ChildSurface).context() == "merged"


def _root_writer_count(app: Stackemic) -> int:
    return app.stack(RootWriter).count()


def test_root_endpoint_calls_merged_child_through_request_registry() -> None:
    merged = _runtime("merged", stacks=[ChildSurface], ctx={"component": "merged"})

    class MergedCaller(Stack(BaseModel)):
        @GET("merged-context")
        def merged_context(self) -> dict[str, str]:
            return {
                "child": self.apps.merged.stack(ChildSurface).context(),
                "namespace": self.ctx.apps["merged"]["component"],
            }

    root = _runtime(
        "root",
        stacks=[MergedCaller],
        database=testing_database_for([MergedCaller, ChildSurface]),
        apps=[merged],
        apps_modes={"merged": "merge"},
    )
    expected = {"child": "merged", "namespace": "merged"}

    with _active_runtime(root):
        assert root.stack(MergedCaller).merged_context() == expected

    caller_path = next(
        route.path for route in root.config.routes if route.method_name == "merged_context"
    )
    with TestClient(root.app) as client:
        response = client.get(caller_path)
        assert response.status_code == 200
        assert response.json() == expected


def test_root_endpoint_commits_merged_child_write_with_root_write() -> None:
    merged = _runtime("merged", stacks=[ChildSurface])

    class MergedWriter(Stack(BaseModel)):
        @POST("write")
        def write(self, name: str) -> str:
            Session.add(RootWriter(name=name))
            self.apps.merged.stack(ChildSurface).create(name=name)
            return name

    root = _runtime(
        "root",
        stacks=[MergedWriter, RootWriter],
        database=testing_database_for([MergedWriter, RootWriter, ChildSurface]),
        apps=[merged],
        apps_modes={"merged": "merge"},
    )

    with _active_runtime(root):
        assert root.stack(MergedWriter).write(name="shared") == "shared"
        assert _root_writer_count(root) == 1
        assert root.apps.merged.stack(ChildSurface).count() == 1


def test_root_endpoint_failure_rolls_back_merged_child_write() -> None:
    merged = _runtime("merged", stacks=[ChildSurface])
    observed: list[int] = []

    class MergedFailure(Stack(BaseModel)):
        @POST("fail")
        def fail(self, name: str) -> str:
            Session.add(RootWriter(name=name))
            self.apps.merged.stack(ChildSurface).create(name=name)
            observed.append(self.apps.merged.stack(ChildSurface).count())
            raise RuntimeError("root failure after merged child write")

    root = _runtime(
        "root",
        stacks=[MergedFailure, RootWriter],
        database=testing_database_for([MergedFailure, RootWriter, ChildSurface]),
        apps=[merged],
        apps_modes={"merged": "merge"},
    )

    with _active_runtime(root):
        with pytest.raises(Exception):
            root.stack(MergedFailure).fail(name="rolled-back")
        assert observed == [1]
        assert _root_writer_count(root) == 0
        assert root.apps.merged.stack(ChildSurface).count() == 0


def test_http_root_endpoint_failure_rolls_back_merged_child_write() -> None:
    merged = _runtime("merged", stacks=[ChildSurface])
    observed: list[int] = []

    class HttpMergedFailure(Stack(BaseModel)):
        @POST("http-fail")
        def http_fail(self, name: str) -> str:
            Session.add(RootWriter(name=name))
            self.apps.merged.stack(ChildSurface).create(name=name)
            observed.append(self.apps.merged.stack(ChildSurface).count())
            raise RuntimeError("root failure after merged child write")

    root = _runtime(
        "root",
        stacks=[HttpMergedFailure, RootWriter],
        database=testing_database_for([HttpMergedFailure, RootWriter, ChildSurface]),
        apps=[merged],
        apps_modes={"merged": "merge"},
    )
    failure_path = next(
        route.path for route in root.config.routes if route.method_name == "http_fail"
    )

    with TestClient(root.app, raise_server_exceptions=False) as client:
        response = client.post(failure_path, json={"name": "rolled-back"})
        assert response.status_code >= 500
        assert observed == [1]
        assert _root_writer_count(root) == 0
        assert root.apps.merged.stack(ChildSurface).count() == 0


def test_async_root_endpoint_failure_rolls_back_merged_child_write() -> None:
    merged = _runtime("merged", stacks=[ChildSurface])
    observed: list[int] = []

    class AsyncMergedFailure(Stack(BaseModel)):
        @POST("async-fail")
        async def async_fail(self, name: str) -> str:
            Session.add(RootWriter(name=name))
            await self.apps.merged.astack(ChildSurface).create(name=name)
            observed.append(await self.apps.merged.astack(ChildSurface).count())
            raise RuntimeError("root failure after merged child write")

    root = _runtime(
        "root",
        stacks=[AsyncMergedFailure, RootWriter],
        database=testing_database_for([AsyncMergedFailure, RootWriter, ChildSurface]),
        apps=[merged],
        apps_modes={"merged": "merge"},
    )

    with _active_runtime(root):
        with pytest.raises(Exception):
            root.stack(AsyncMergedFailure).async_fail(name="rolled-back")
        assert observed == [1]
        assert _root_writer_count(root) == 0
        assert root.apps.merged.stack(ChildSurface).count() == 0


def test_root_endpoint_failure_keeps_preserved_child_commit() -> None:
    preserved = _runtime("preserved", stacks=[ChildSurface])
    observed: list[int] = []

    class PreservedFailure(Stack(BaseModel)):
        @POST("fail")
        def fail(self, name: str) -> str:
            Session.add(RootWriter(name=name))
            self.apps.preserved.stack(ChildSurface).create(name=name)
            observed.append(self.apps.preserved.stack(ChildSurface).count())
            raise RuntimeError("root failure after preserved child write")

    root = _runtime(
        "root",
        stacks=[PreservedFailure, RootWriter],
        database=testing_database_for([PreservedFailure, RootWriter]),
        apps=[preserved],
        apps_modes={"preserved": "preserve"},
    )

    with _active_runtime(root):
        with pytest.raises(Exception):
            root.stack(PreservedFailure).fail(name="committed")
        assert observed == [1]
        assert _root_writer_count(root) == 0
        assert root.apps.preserved.stack(ChildSurface).count() == 1


def test_async_root_endpoint_awaits_merged_child_through_astack() -> None:
    merged = _runtime("merged", stacks=[ChildSurface], ctx={"component": "merged"})

    class AsyncMergedCaller(Stack(BaseModel)):
        @GET("async-merged-context")
        async def async_merged_context(self) -> str:
            return await self.apps.merged.astack(ChildSurface).context()

    root = _runtime(
        "root",
        stacks=[AsyncMergedCaller],
        database=testing_database_for([AsyncMergedCaller, ChildSurface]),
        apps=[merged],
        apps_modes={"merged": "merge"},
    )

    with _active_runtime(root):
        assert root.stack(AsyncMergedCaller).async_merged_context() == "merged"


def test_root_endpoint_call_into_merged_child_runs_child_policy() -> None:
    events: list[str] = []

    def child_auth(*_args) -> None:
        events.append("child:auth")

    merged = Stackemic(
        "merged",
        stacks=[ChildSurface],
        database=testing_database_for([ChildSurface]),
        mode="dev",
        schema_management={"mode": "bootstrap"},
        policy_defaults={"auth": {"enabled": True, "required": False}},
        auth_policy=child_auth,
        ctx={"component": "merged"},
    )

    class PolicyCaller(Stack(BaseModel)):
        @GET("policy-context")
        def policy_context(self) -> str:
            return self.apps.merged.stack(ChildSurface).context()

    root = _runtime(
        "root",
        stacks=[PolicyCaller],
        database=testing_database_for([PolicyCaller, ChildSurface]),
        apps=[merged],
        apps_modes={"merged": "merge"},
    )

    with _active_runtime(root):
        assert root.stack(PolicyCaller).policy_context() == "merged"

    assert "child:auth" in events


def test_topology_keeps_root_identity_and_projects_child_applications() -> None:
    from stackemic.adapters.sdk.runtime_asgi import RuntimeASGIAdapter

    merged = _runtime("merged", stacks=[ChildSurface])
    preserved = _runtime("preserved", stacks=[ChildSurface])
    root = _runtime(
        "root",
        stacks=[RootSurface],
        database=testing_database_for([RootSurface, ChildSurface]),
        apps=[merged, preserved],
        apps_modes={"merged": "merge", "preserved": "preserve"},
        adapters=[RuntimeASGIAdapter()],
    )

    topology = build_runtime_topology(
        root,
        adapter_documents={
            output_name: output.documentation.project(None).document
            for output_name, output in root.outputs.items()
        },
        additional_exposures={},
        plugin_applications=[],
    )

    assert topology["project_key"] == "root"
    assert topology["applications"] == {
        "merged": {
            "mode": "merge",
            "mount_path": None,
            "project_key": "root",
            "source_project_key": "merged",
            "runtime_status": "assembled",
        },
        "preserved": {
            "mode": "preserve",
            "mount_path": "/apps/preserved",
            "project_key": "preserved",
            "source_project_key": "preserved",
            "runtime_status": "assembled",
        },
    }
    merged_stack = next(
        stack for stack in topology["stacks"].values() if stack["stack_name"] == "ChildSurface"
    )
    assert merged_stack["application_id"] == "merged"


def test_sync_publishes_mixed_application_clients_under_root_project_key(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(tmp_path / "cache"))
    merged = _runtime(
        "merged",
        stacks=[ChildSurface],
        project_root=tmp_path / "merged",
        prefix="/merged-api",
    )
    preserved = _runtime(
        "preserved",
        stacks=[ChildSurface],
        project_root=tmp_path / "preserved",
        prefix="/preserved-api",
    )
    # The merged child's prefix has no effect: its routes use the root's prefix.
    with pytest.warns(UserWarning, match="Merged application 'merged' sets prefix"):
        root = _runtime(
            "root",
            stacks=[RootSurface],
            database=testing_database_for([RootSurface, ChildSurface]),
            apps=[merged, preserved],
            apps_modes={"merged": "merge", "preserved": "preserve"},
            project_root=tmp_path / "root",
            prefix="/api",
        )

    sync_result = root.sync()
    payload = json.loads(Path(sync_result["artifacts"]).read_text(encoding="utf-8"))

    assert sync_result["project_key"] == "root"
    assert payload["application"]["id"] == "root"
    assert payload["applications"]["merged"] == {
        "mode": "merge",
        "mount_path": None,
        "project_key": "root",
        "source_project_key": "merged",
    }
    preserved_client = payload["applications"]["preserved"]
    assert preserved_client["mode"] == "preserve"
    assert preserved_client["mount_path"] == "/apps/preserved"
    assert preserved_client["project_key"] == "preserved"
    assert preserved_client["source_project_key"] == "preserved"
    assert preserved_client["artifacts"]["application"]["id"] == "preserved"
    assert preserved_client["artifacts"]["base_url"] == "/apps/preserved"
    assert all(
        endpoint["path"].startswith("/preserved-api")
        for endpoint in preserved_client["artifacts"]["endpoints"].values()
    )
    assert (tmp_path / "cache" / "projects" / "preserved").is_dir()


def test_sync_rebases_nested_preserved_application_mounts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(tmp_path / "cache"))
    grandchild = _runtime(
        "grandchild",
        stacks=[ChildSurface],
        project_root=tmp_path / "grandchild",
    )
    child = _runtime(
        "child",
        stacks=[RootSurface],
        apps=[grandchild],
        apps_modes={"grandchild": "preserve"},
        project_root=tmp_path / "child",
    )
    root = _runtime(
        "root",
        stacks=[RootSurface],
        apps=[child],
        apps_modes={"child": "preserve"},
        project_root=tmp_path / "root",
    )

    sync_result = root.sync()
    payload = json.loads(Path(sync_result["artifacts"]).read_text(encoding="utf-8"))
    child_artifacts = payload["applications"]["child"]["artifacts"]
    grandchild_record = child_artifacts["applications"]["grandchild"]

    assert child_artifacts["base_url"] == "/apps/child"
    assert grandchild_record["mount_path"] == "/apps/child/apps/grandchild"
    assert grandchild_record["artifacts"]["base_url"] == "/apps/child/apps/grandchild"
