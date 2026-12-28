from __future__ import annotations

from dataclasses import dataclass

import pytest
from stackemic import GET, Model, Stack, Stackemic
from stackemic.tooling.commands.app_lifecycle import (
    LifecycleContext,
    load_app_with_lifecycle,
)
from stackemic.tooling.testing.helpers import testing_database_for

from ._entrypoints import bind_mcp


@dataclass
class FactoryCall:
    mode: str | None = None
    project_root: str | None = None
    workspace_path: str | None = None
    database_path: str | None = None
    cache_dir: str | None = None
    service_home: str | None = None
    runtime_origin: str | None = None


_factory_call: FactoryCall | None = None


def lifecycle_app_factory(
    mode=None,
    project_root=None,
    workspace_path=None,
    database_path=None,
    cache_dir=None,
    service_home=None,
    runtime_origin=None,
):
    global _factory_call
    _factory_call = FactoryCall(
        mode=mode,
        project_root=project_root,
        workspace_path=workspace_path,
        database_path=database_path,
        cache_dir=cache_dir,
        service_home=service_home,
        runtime_origin=runtime_origin,
    )

    class LifecycleItem(Model):
        __tablename__ = "lifecycle_items"

        id: int

        @GET("")
        def list(self) -> list[dict[str, str]]:
            return [{"kind": "lifecycle"}]

    from stackemic.adapters.fastmcp import FastMCPAdapter
    from stackemic.tooling.testing.helpers import unique_instance_name

    runtime = Stackemic(
        unique_instance_name("lifecycle-test"),
        stacks=[Stack(LifecycleItem)],
        database=testing_database_for([LifecycleItem]),
        adapters=[FastMCPAdapter()],
        plugins=[],
        policy_defaults={"auth": {"enabled": False, "required": False}},
    )
    bind_mcp(runtime, include=("LifecycleItem.*",), access=False)

    return runtime


def _factory_app_ref() -> str:
    return f"{__name__}:lifecycle_app_factory"


@pytest.mark.integration
def test_lifecycle_loader_invokes_factory_with_dev_mode():
    global _factory_call
    _factory_call = None

    load_app_with_lifecycle(
        _factory_app_ref(),
        context=LifecycleContext(mode="dev"),
    )

    assert _factory_call is not None
    assert _factory_call.mode == "dev"


@pytest.mark.integration
def test_lifecycle_loader_invokes_factory_with_prod_mode():
    global _factory_call
    _factory_call = None

    load_app_with_lifecycle(
        _factory_app_ref(),
        context=LifecycleContext(mode="prod"),
    )

    assert _factory_call is not None
    assert _factory_call.mode == "prod"


@pytest.mark.integration
@pytest.mark.asyncio
async def test_in_process_mcp_client_lists_generated_tools():
    global _factory_call
    _factory_call = None

    app = load_app_with_lifecycle(
        _factory_app_ref(),
        context=LifecycleContext(mode="dev"),
    )

    async with app.mcp.client("default") as client:
        tools = {tool.name for tool in await client.list_tools()}
        assert tools == {"lifecycleitem_list"}


@pytest.mark.integration
def test_lifecycle_loader_with_all_explicit_inputs():
    global _factory_call
    _factory_call = None

    ctx = LifecycleContext(
        mode="dev",
        project_root="/tmp/my-project",
        workspace_path="/tmp/my-workspace",
        database_path="/tmp/my-db.sqlite",
        cache_dir="/tmp/my-cache",
        service_home="/tmp/my-service",
    )

    load_app_with_lifecycle(
        _factory_app_ref(),
        context=ctx,
    )

    assert _factory_call is not None
    assert _factory_call.mode == "dev"
    assert _factory_call.project_root == "/tmp/my-project"
    assert _factory_call.workspace_path == "/tmp/my-workspace"
    assert _factory_call.database_path == "/tmp/my-db.sqlite"
    assert _factory_call.cache_dir == "/tmp/my-cache"
    assert _factory_call.service_home == "/tmp/my-service"
