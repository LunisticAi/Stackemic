from __future__ import annotations

import asyncio
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from typing import Any, AsyncIterator, Iterator

import anyio
import pytest
from anyio.from_thread import start_blocking_portal
from stackemic import POST, BaseModel, Session, Stack, Stackemic
from stackemic.core.context.endpoint import get_current_endpoint_context
from stackemic.core.errors import StackemicError
from stackemic.core.models.decorators import endpoint_original
from stackemic.plugins.sdk import (
    PluginContext,
    PluginContribution,
    PrivateMethodBinding,
    PrivateMethodInvoker,
)
from stackemic.runtime.serve.execution.managed import PortalEventStream
from stackemic.tooling.testing.helpers import LifespanTestClient as TestClient
from stackemic.tooling.testing.helpers import testing_database_for

from ._entrypoints import bind_cli, bind_mcp


class CapabilityRecord(BaseModel):
    __tablename__ = "plugin_capability_records"

    label: str

    def record(self, label: str) -> str:
        Session.add(CapabilityRecord(label=label))
        return label

    async def record_async(self, label: str) -> str:
        await anyio.sleep(0)
        Session.add(CapabilityRecord(label=label))
        return label

    def record_then_fail(self, label: str) -> None:
        Session.add(CapabilityRecord(label=label))
        raise RuntimeError("managed capability failure")

    async def record_slowly(self, label: str, delay: float) -> str:
        Session.add(CapabilityRecord(label=label))
        await anyio.sleep(delay)
        return label

    def stream_sync(self, label: str) -> Iterator[str]:
        Session.add(CapabilityRecord(label=label))
        yield f"{label}:0"
        yield f"{label}:1"

    async def stream_async(self, label: str) -> AsyncIterator[str]:
        Session.add(CapabilityRecord(label=label))
        yield f"{label}:0"
        await anyio.sleep(0)
        yield f"{label}:1"

    async def stream_failure(self, label: str) -> AsyncIterator[str]:
        Session.add(CapabilityRecord(label=label))
        yield label
        raise RuntimeError("managed stream failure")

    async def stream_slowly(self, label: str) -> AsyncIterator[str]:
        Session.add(CapabilityRecord(label=label))
        yield f"{label}:0"
        await anyio.sleep(30)
        yield f"{label}:1"

    async def probe(self, label: str) -> dict[str, Any]:
        await anyio.sleep(0.02)
        return {
            "label": label,
            "session": id(Session.require_bound()),
            "context": get_current_endpoint_context(),
        }

    def labels(self) -> list[str]:
        return [
            row.label
            for row in Session.query(CapabilityRecord).order_by(CapabilityRecord.label).all()
        ]

    @POST
    def public_record(self, label: str) -> str:
        return label

    def undecorated(self, label: str) -> str:
        return label


class SiblingCapabilityRecord(BaseModel):
    __tablename__ = "sibling_plugin_capability_records"

    label: str

    def record(self, label: str) -> str:
        Session.add(SiblingCapabilityRecord(label=label))
        return label


class UnmountedCapabilityRecord(BaseModel):
    def hidden(self, label: str) -> str:
        return label


class _ManagedCapabilityPlugin:
    def __init__(
        self,
        name: str,
        operations: tuple[Any, ...],
        *,
        allow_cross_scope: bool = False,
    ) -> None:
        self.name = name
        self.operations = operations
        self.allow_cross_scope = allow_cross_scope
        self.private: PrivateMethodInvoker | None = None
        self.scope = None

    def _bind(self, private: PrivateMethodInvoker) -> None:
        if self.private is not None:
            raise AssertionError("managed capability bound more than once")
        self.private = private

    def build(self, ctx: PluginContext) -> PluginContribution:
        self.scope = ctx.scope
        return PluginContribution(
            private_method_bindings=(
                PrivateMethodBinding(
                    methods=self.operations,
                    bind=self._bind,
                    allow_cross_scope=self.allow_cross_scope,
                ),
            )
        )

    def require_private(self) -> PrivateMethodInvoker:
        assert self.private is not None
        return self.private


def _runtime(
    tmp_path: Path,
    *,
    app_plugins: tuple[_ManagedCapabilityPlugin, ...] = (),
    record_plugins: tuple[_ManagedCapabilityPlugin, ...] = (),
    sibling_plugins: tuple[_ManagedCapabilityPlugin, ...] = (),
    timeout: float = 30.0,
) -> Stackemic:
    record_stack = Stack(CapabilityRecord, plugins=list(record_plugins))
    sibling_stack = Stack(SiblingCapabilityRecord, plugins=list(sibling_plugins))
    return Stackemic(
        "plugin-managed-capability-tests",
        stacks=[record_stack, sibling_stack],
        database=testing_database_for([CapabilityRecord, SiblingCapabilityRecord]),
        plugins=list(app_plugins),
        request_timeout_seconds=timeout,
        project_root=tmp_path,
        policy_defaults={"auth": {"enabled": False}},
    )


@pytest.mark.integration
def test_capability_is_bound_at_boot_and_lifespan_gated(tmp_path: Path) -> None:
    plugin = _ManagedCapabilityPlugin("lifecycle", (CapabilityRecord.record,))
    app = _runtime(tmp_path, app_plugins=(plugin,))
    capability = plugin.require_private()

    assert not hasattr(capability, "private_registry")
    assert not hasattr(capability, "executor")
    with pytest.raises(RuntimeError, match="lifespan|running"):
        capability.run(CapabilityRecord.record, {"label": "before"})

    with TestClient(app.app):
        assert capability.run(CapabilityRecord.record, {"label": "during"}) == "during"

    with pytest.raises(RuntimeError, match="lifespan|running"):
        capability.run(CapabilityRecord.record, {"label": "after"})


@pytest.mark.integration
@pytest.mark.parametrize(
    ("target", "message"),
    (
        (CapabilityRecord.public_record, "public"),
        (UnmountedCapabilityRecord.hidden, "mounted"),
    ),
)
def test_boot_rejects_public_or_unmounted_targets(
    tmp_path: Path,
    target: Any,
    message: str,
) -> None:
    plugin = _ManagedCapabilityPlugin("invalid-target", (target,))
    with pytest.raises((LookupError, TypeError), match=message):
        _runtime(tmp_path, app_plugins=(plugin,))


@pytest.mark.integration
def test_boot_accepts_a_bare_method_of_a_mounted_model(tmp_path: Path) -> None:
    plugin = _ManagedCapabilityPlugin("bare-method", (CapabilityRecord.undecorated,))
    app = _runtime(tmp_path, app_plugins=(plugin,))
    capability = plugin.require_private()

    with TestClient(app.app):
        assert capability.run(CapabilityRecord.undecorated, {"label": "bare"}) == "bare"


@pytest.mark.integration
def test_invoker_rejects_undeclared_callable_and_non_callable_tokens(tmp_path: Path) -> None:
    plugin = _ManagedCapabilityPlugin("allowlist", (CapabilityRecord.record,))
    app = _runtime(tmp_path, app_plugins=(plugin,))
    capability = plugin.require_private()

    with TestClient(app.app):
        with pytest.raises(PermissionError, match="not declared"):
            capability.run(CapabilityRecord.labels, {})
        with pytest.raises(TypeError, match="callable"):
            capability.run("forged-operation-id", {})  # type: ignore[arg-type]

        def forged(label: str) -> str:
            return label

        forged.__stackemic_endpoint_original__ = endpoint_original(  # type: ignore[attr-defined]
            CapabilityRecord.record
        )
        with pytest.raises(PermissionError, match="not declared"):
            capability.run(forged, {"label": "forged-callable"})


@pytest.mark.integration
def test_stack_scope_is_enforced_and_cross_scope_requires_explicit_grant(
    tmp_path: Path,
) -> None:
    denied = _ManagedCapabilityPlugin("denied-cross-scope", (SiblingCapabilityRecord.record,))
    with pytest.raises(PermissionError, match="cross-scope"):
        _runtime(tmp_path, record_plugins=(denied,))

    own = _ManagedCapabilityPlugin("own-scope", (CapabilityRecord.record,))
    granted = _ManagedCapabilityPlugin(
        "granted-cross-scope",
        (SiblingCapabilityRecord.record,),
        allow_cross_scope=True,
    )
    app = _runtime(tmp_path, record_plugins=(own, granted))

    assert own.scope.kind == "stack"
    assert granted.scope.id == own.scope.id
    with TestClient(app.app):
        assert (
            own.require_private().run(
                CapabilityRecord.record,
                {"label": "own"},
            )
            == "own"
        )
        assert (
            granted.require_private().run(
                SiblingCapabilityRecord.record,
                {"label": "sibling"},
            )
            == "sibling"
        )


@pytest.mark.integration
def test_app_scope_can_declare_operations_from_multiple_stacks(tmp_path: Path) -> None:
    plugin = _ManagedCapabilityPlugin(
        "app-scope",
        (CapabilityRecord.record, SiblingCapabilityRecord.record),
    )
    app = _runtime(tmp_path, app_plugins=(plugin,))
    capability = plugin.require_private()

    assert plugin.scope.kind == "app"
    with TestClient(app.app):
        assert capability.run(CapabilityRecord.record, {"label": "one"}) == "one"
        assert capability.run(SiblingCapabilityRecord.record, {"label": "two"}) == "two"


@pytest.mark.integration
def test_sync_async_and_streaming_calls_share_managed_transaction_semantics(
    tmp_path: Path,
) -> None:
    plugin = _ManagedCapabilityPlugin(
        "execution-shapes",
        (
            CapabilityRecord.record,
            CapabilityRecord.record_async,
            CapabilityRecord.stream_sync,
            CapabilityRecord.stream_async,
            CapabilityRecord.stream_failure,
            CapabilityRecord.labels,
        ),
    )
    app = _runtime(tmp_path, app_plugins=(plugin,))
    capability = plugin.require_private()

    async def _invoke_async_shapes() -> tuple[str, list[str]]:
        recorded = await capability.invoke(
            CapabilityRecord.record_async,
            {"label": "async"},
        )
        stream = await capability.invoke(
            CapabilityRecord.stream_async,
            {"label": "async-stream"},
        )
        async with stream:
            return recorded, [item async for item in stream]

    with TestClient(app.app):
        assert capability.run(CapabilityRecord.record, {"label": "sync"}) == "sync"
        with capability.run(
            CapabilityRecord.stream_sync,
            {"label": "sync-stream"},
        ) as stream:
            assert list(stream) == ["sync-stream:0", "sync-stream:1"]
        assert asyncio.run(_invoke_async_shapes()) == (
            "async",
            ["async-stream:0", "async-stream:1"],
        )

        async def _consume_failure() -> None:
            stream = await capability.invoke(
                CapabilityRecord.stream_failure,
                {"label": "failed-stream"},
            )
            async with stream:
                async for _item in stream:
                    pass

        with pytest.raises(RuntimeError, match="managed stream failure"):
            asyncio.run(_consume_failure())
        assert capability.run(CapabilityRecord.labels, {}) == [
            "async",
            "async-stream",
            "sync",
            "sync-stream",
        ]


@pytest.mark.integration
def test_sync_and_async_stream_early_close_roll_back(tmp_path: Path) -> None:
    plugin = _ManagedCapabilityPlugin(
        "stream-close",
        (
            CapabilityRecord.stream_sync,
            CapabilityRecord.stream_async,
            CapabilityRecord.labels,
        ),
    )
    app = _runtime(tmp_path, app_plugins=(plugin,))
    capability = plugin.require_private()

    async def _close_async_stream() -> None:
        stream = await capability.invoke(
            CapabilityRecord.stream_async,
            {"label": "async-closed"},
        )
        async with stream:
            assert await anext(stream) == "async-closed:0"

    with TestClient(app.app):
        with capability.run(
            CapabilityRecord.stream_sync,
            {"label": "sync-closed"},
        ) as stream:
            assert next(stream) == "sync-closed:0"
        asyncio.run(_close_async_stream())
        assert capability.run(CapabilityRecord.labels, {}) == []


@pytest.mark.integration
def test_async_stream_context_closes_immediately_on_consumer_error_and_rolls_back(
    tmp_path: Path,
) -> None:
    plugin = _ManagedCapabilityPlugin(
        "consumer-error",
        (
            CapabilityRecord.stream_slowly,
            CapabilityRecord.labels,
        ),
    )
    app = _runtime(tmp_path, app_plugins=(plugin,))
    capability = plugin.require_private()

    async def _consumer_failure() -> None:
        stream = await capability.invoke(
            CapabilityRecord.stream_slowly,
            {"label": "consumer-failed"},
        )
        async with stream:
            assert await anext(stream) == "consumer-failed:0"
            raise RuntimeError("consumer failed")

    with TestClient(app.app):
        with pytest.raises(RuntimeError, match="consumer failed"):
            asyncio.run(_consumer_failure())
        assert app._managed_execution._active == 0
        assert capability.run(CapabilityRecord.labels, {}) == []


@pytest.mark.integration
def test_plugin_streams_require_context_managed_ownership_before_start(
    tmp_path: Path,
) -> None:
    plugin = _ManagedCapabilityPlugin(
        "owned-stream",
        (
            CapabilityRecord.stream_slowly,
            CapabilityRecord.labels,
        ),
    )
    app = _runtime(tmp_path, app_plugins=(plugin,))
    capability = plugin.require_private()

    async def _unowned_async_stream() -> None:
        stream = await capability.invoke(
            CapabilityRecord.stream_slowly,
            {"label": "unowned-async"},
        )
        with pytest.raises(RuntimeError, match="async with"):
            await anext(stream)

    with TestClient(app.app):
        stream = capability.run(
            CapabilityRecord.stream_slowly,
            {"label": "unowned-sync"},
        )
        with pytest.raises(RuntimeError, match="with"):
            next(stream)
        asyncio.run(_unowned_async_stream())
        assert app._managed_execution._active == 0
        assert capability.run(CapabilityRecord.labels, {}) == []


@pytest.mark.integration
def test_admitted_sync_stream_survives_transition_to_draining(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plugin = _ManagedCapabilityPlugin(
        "drain-race",
        (CapabilityRecord.stream_sync,),
    )
    app = _runtime(tmp_path, app_plugins=(plugin,))
    capability = plugin.require_private()
    service = app._managed_execution

    with TestClient(app.app):
        original_portal_call = service._portal_call

        def race_after_admission(*args: Any, **kwargs: Any) -> Any:
            result = original_portal_call(*args, **kwargs)
            with service._condition:
                service._state = "draining"
            return result

        monkeypatch.setattr(service, "_portal_call", race_after_admission)
        try:
            stream_context = capability.run(
                CapabilityRecord.stream_sync,
                {"label": "admitted"},
            )
            with stream_context as stream:
                assert next(stream) == "admitted:0"
            assert service._active == 0
        finally:
            with service._condition:
                service._state = "running"


@pytest.mark.integration
def test_async_stream_cancellation_and_cross_task_close_release_admission(
    tmp_path: Path,
) -> None:
    plugin = _ManagedCapabilityPlugin(
        "async-stream-cancellation",
        (
            CapabilityRecord.stream_slowly,
            CapabilityRecord.labels,
        ),
    )
    app = _runtime(tmp_path, app_plugins=(plugin,))
    capability = plugin.require_private()

    async def _cancel_consumer() -> None:
        stream = await capability.invoke(
            CapabilityRecord.stream_slowly,
            {"label": "cancelled-stream"},
        )
        async with stream:
            assert await anext(stream) == "cancelled-stream:0"
            pending = asyncio.create_task(anext(stream))
            await asyncio.sleep(0.01)
            pending.cancel()
            with pytest.raises(asyncio.CancelledError):
                await pending

    async def _close_from_another_task() -> None:
        stream = await capability.invoke(
            CapabilityRecord.stream_slowly,
            {"label": "cross-task-closed"},
        )
        async with stream:
            assert await anext(stream) == "cross-task-closed:0"
            await asyncio.create_task(stream.aclose())

    with TestClient(app.app):
        asyncio.run(_cancel_consumer())
        asyncio.run(_close_from_another_task())
        assert app._managed_execution._active == 0
        assert capability.run(CapabilityRecord.labels, {}) == []


@pytest.mark.integration
def test_draining_rejects_new_admission_until_existing_stream_closes(
    tmp_path: Path,
) -> None:
    plugin = _ManagedCapabilityPlugin(
        "draining",
        (
            CapabilityRecord.stream_sync,
            CapabilityRecord.record,
        ),
    )
    app = _runtime(tmp_path, app_plugins=(plugin,))
    capability = plugin.require_private()

    with TestClient(app.app):
        stream_context = capability.run(
            CapabilityRecord.stream_sync,
            {"label": "active-stream"},
        )
        with stream_context as stream:
            assert next(stream) == "active-stream:0"
            stopped = threading.Event()

            def stop() -> None:
                asyncio.run(app._managed_execution.stop())
                stopped.set()

            thread = threading.Thread(target=stop)
            thread.start()
            deadline = time.monotonic() + 30
            while app._managed_execution._state != "draining" and time.monotonic() < deadline:
                time.sleep(0.01)
            assert app._managed_execution._state == "draining"
            with pytest.raises(RuntimeError, match="lifespan|running"):
                capability.run(CapabilityRecord.record, {"label": "rejected"})
        thread.join(timeout=30)
        assert stopped.is_set()


@pytest.mark.integration
def test_failure_timeout_and_cancellation_roll_back(tmp_path: Path) -> None:
    plugin = _ManagedCapabilityPlugin(
        "transactions",
        (
            CapabilityRecord.record_then_fail,
            CapabilityRecord.record_slowly,
            CapabilityRecord.labels,
        ),
    )
    app = _runtime(tmp_path, app_plugins=(plugin,), timeout=0.03)
    capability = plugin.require_private()

    async def _cancel_slow_call() -> None:
        task = asyncio.create_task(
            capability.invoke(
                CapabilityRecord.record_slowly,
                {"label": "cancelled", "delay": 10.0},
            )
        )
        await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    with TestClient(app.app):
        with pytest.raises(RuntimeError, match="managed capability failure"):
            capability.run(
                CapabilityRecord.record_then_fail,
                {"label": "failed"},
            )
        with pytest.raises(StackemicError, match="timed out"):
            capability.run(
                CapabilityRecord.record_slowly,
                {"label": "timed-out", "delay": 0.2},
            )
        asyncio.run(_cancel_slow_call())
        assert capability.run(CapabilityRecord.labels, {}) == []


@pytest.mark.integration
def test_capabilities_are_instance_isolated_and_concurrent_calls_get_fresh_contexts(
    tmp_path: Path,
) -> None:
    first = _ManagedCapabilityPlugin(
        "first-instance",
        (CapabilityRecord.probe,),
    )
    second = _ManagedCapabilityPlugin(
        "second-instance",
        (CapabilityRecord.record,),
    )
    app = _runtime(tmp_path, app_plugins=(first, second))
    first_capability = first.require_private()
    second_capability = second.require_private()

    with TestClient(app.app):
        with pytest.raises(PermissionError):
            first_capability.run(CapabilityRecord.record, {"label": "forbidden"})
        with pytest.raises(PermissionError):
            second_capability.run(CapabilityRecord.probe, {"label": "forbidden"})
        barrier = threading.Barrier(8)

        def invoke(index: int) -> dict[str, Any]:
            barrier.wait(timeout=10)
            return first_capability.run(
                CapabilityRecord.probe,
                {"label": f"probe-{index}"},
                request_id=f"request-{index}",
            )

        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(invoke, range(8)))

    assert len({result["session"] for result in results}) == 8
    assert len({id(result["context"]) for result in results}) == 8


@pytest.mark.integration
def test_sync_call_on_the_application_resource_loop_is_rejected(tmp_path: Path) -> None:
    plugin = _ManagedCapabilityPlugin("portal-loop", (CapabilityRecord.record,))
    app = _runtime(tmp_path, app_plugins=(plugin,))
    capability = plugin.require_private()

    with TestClient(app.app):
        portal = app._managed_execution._portal
        assert portal is not None
        with pytest.raises(RuntimeError, match="application resource loop thread"):
            portal.call(
                capability.run,
                CapabilityRecord.record,
                {"label": "invalid"},
            )


@pytest.mark.integration
@pytest.mark.asyncio
async def test_capability_does_not_project_private_methods_or_secrets(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pytest.importorskip("fastmcp")
    from stackemic.adapters.cli import TyperAdapter
    from stackemic.adapters.fastapi import FastAPIAdapter
    from stackemic.adapters.fastmcp import FastMCPAdapter
    from stackemic.adapters.swagger import SwaggerAdapter

    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.chdir(tmp_path)
    plugin = _ManagedCapabilityPlugin(
        "projection",
        (CapabilityRecord.record,),
    )
    app = Stackemic(
        "plugin-managed-capability-projection",
        stacks=[Stack(CapabilityRecord)],
        database=testing_database_for([CapabilityRecord]),
        adapters=[
            FastAPIAdapter(),
            TyperAdapter(),
            FastMCPAdapter(),
            SwaggerAdapter(),
        ],
        plugins=[plugin],
        mode="dev",
        runtime_tools="dev",
        project_root=Path(__file__).resolve().parents[4],
        policy_defaults={"auth": {"enabled": False}},
    )
    bind_cli(app, include=("*",), access=False)
    bind_mcp(app, include=("*",), access=False)
    private_method = app._managed_execution.private_registry.resolve_callable(
        CapabilityRecord.record
    )
    assert private_method is not None
    assert all(
        (route.owner, route.method_name) != ("CapabilityRecord", "record")
        for route in app.config.iter_routes()
    )

    app.sync()
    with TestClient(app.app, base_url="http://127.0.0.1:9012") as client:
        assert (
            plugin.require_private().run(
                CapabilityRecord.record,
                {"label": "managed-only"},
            )
            == "managed-only"
        )
        assert client.post(private_method.path, json={"label": "public"}).status_code == 404

        openapi_response = client.get("/_stackemic/swagger/openapi.json")
        assert openapi_response.status_code == 200
        openapi = openapi_response.json()
        assert private_method.path not in openapi["paths"]
        assert all(
            operation.get("operationId") != "CapabilityRecord_record"
            for path_item in openapi["paths"].values()
            for operation in path_item.values()
            if isinstance(operation, dict)
        )

        artifacts_response = client.get("/_stackemic/artifacts")
        assert artifacts_response.status_code == 200
        artifacts = artifacts_response.json()
        assert all(
            endpoint.get("method_name") != "record" for endpoint in artifacts["endpoints"].values()
        )
        assert all(
            "record" not in stack.get("methods", {}) for stack in artifacts["stacks"].values()
        )
        assert private_method.id not in repr(artifacts)

        devtools_response = client.get("/_stackemic/devtools/view?fresh=true")
        assert devtools_response.status_code == 200
        devtools = devtools_response.json()
        assert all(
            endpoint.get("method_name") != "record" for endpoint in devtools["endpoints"].values()
        )
        assert private_method.id not in repr(devtools)

        assert all(
            (mapping.route_spec.owner, mapping.route_spec.method_name)
            != ("CapabilityRecord", "record")
            for mapping in app.cli.mappings
        )
        assert app.cli.to_dict()["names"] == ["capabilityrecord public-record"]

        async with app.mcp.client("default") as mcp_client:
            assert {tool.name for tool in await mcp_client.list_tools()} == {
                "capabilityrecord_public_record"
            }
            assert await mcp_client.list_resources() == []
            templates = await mcp_client.list_resource_templates()
            assert [str(template.uri_template) for template in templates] == [
                "stackemic://tool-results/{snapshot_id}{?path,page,page_size}"
            ]
            assert await mcp_client.list_prompts() == []

    applications = app._plugin_manager.describe_applications()
    projection = repr(applications)
    assert "CapabilityRecord.record" not in projection
    assert any(
        "private_method_bindings" in application["contribution_kinds"]
        for application in applications
    )


class _SlowClosingIterator:
    def __init__(self) -> None:
        self.closing = threading.Event()
        self.closed = threading.Event()

    def __aiter__(self) -> _SlowClosingIterator:
        return self

    async def __anext__(self) -> str:
        return "item"

    async def aclose(self) -> None:
        self.closing.set()
        await anyio.sleep(0.05)
        self.closed.set()


@pytest.mark.integration
@pytest.mark.parametrize("consumed", (1, 0))
def test_portal_stream_close_waits_for_the_iterator(consumed: int) -> None:
    iterator = _SlowClosingIterator()
    with start_blocking_portal() as portal:
        stream = PortalEventStream(portal, iterator)
        for _ in range(consumed):
            assert next(stream) == "item"
        stream.close()
        assert iterator.closed.is_set()


@pytest.mark.integration
def test_portal_stream_close_survives_a_cancelling_portal_stop() -> None:
    iterator = _SlowClosingIterator()
    with start_blocking_portal() as portal, ThreadPoolExecutor(max_workers=1) as pool:
        stream = PortalEventStream(portal, iterator)
        assert next(stream) == "item"
        closing = pool.submit(stream.close)
        assert iterator.closing.wait(timeout=10)
        portal.call(portal.stop, True)
        closing.result(timeout=10)
    # A portal that already refuses calls closes the iterator before it ends.
    assert iterator.closed.is_set()


@pytest.mark.integration
@pytest.mark.parametrize(
    "refusal",
    (
        "This portal is not running",
        "This task group is not active; no new tasks can be started.",
    ),
)
def test_portal_stream_close_accepts_a_stopped_portal(refusal: str) -> None:
    def call(*_args: Any) -> None:
        raise RuntimeError(refusal)

    portal: Any = SimpleNamespace(start_task_soon=lambda _func: Future(), call=call)
    PortalEventStream(portal, _SlowClosingIterator()).close()
