"""An endpoint checks an explicit path argument against the workspace roots of the server."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx
import pytest
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport
from stackemic import GET, BaseModel, Stack, Stackemic
from stackemic.adapters.fastmcp import FastMCPAdapter
from stackemic.core.contracts.workspace import RUNTIME_BRIDGE, RUNTIME_BRIDGE_STATE_KEY
from stackemic.tooling.testing.helpers import testing_database_for


class Documents(Stack(BaseModel)):
    __tablename__ = "mcp_workspace_documents"

    @GET("read", auth=False)
    def read(self, path: str) -> dict[str, str]:
        return {"path": str(self.plugins.mcp.workspaces.resolve(path))}


def _api(*roots: Path) -> Stackemic:
    api = Stackemic(
        "mcp-workspaces",
        stacks=[Documents],
        database=testing_database_for([Documents]),
        adapters=["starlette", FastMCPAdapter()],
    )
    api.fastmcp.server("files", workspace_roots=tuple(str(root) for root in roots))
    return api


@pytest.fixture
def tree(tmp_path: Path) -> dict[str, Path]:
    root = tmp_path / "work"
    sibling = tmp_path / "work-secret"
    for directory in (root, sibling):
        directory.mkdir()
        (directory / "note.txt").write_text("x", encoding="utf-8")
    (root / "out").symlink_to(sibling, target_is_directory=True)
    return {"root": root, "sibling": sibling}


async def _call(api: Stackemic, app: Any, url: str, path: str) -> Any:
    transport = StreamableHttpTransport(
        url,
        httpx_client_factory=lambda **kwargs: httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), **kwargs
        ),
    )
    async with api.app.router.lifespan_context(api.app), Client(transport) as client:
        return await client.call_tool("documents_read", {"path": path}, raise_on_error=False)


def _refused(result: Any, *roots: Path) -> bool:
    text = str(result.content)
    assert all(str(root) not in text for root in roots), text
    return result.is_error and "workspace_path_refused" in text


@pytest.mark.asyncio
async def test_a_path_inside_a_root_passes_over_http(tree: dict[str, Path]) -> None:
    api = _api(tree["root"])
    note = tree["root"] / "note.txt"

    result = await _call(api, api.app, "http://testserver/mcp/files", str(note))

    assert result.structured_content == {"path": str(note.resolve())}


@pytest.mark.parametrize(
    "path",
    [
        "{sibling}/note.txt",
        "{root}/../work-secret/note.txt",
        "{root}/out/note.txt",
        "note.txt",
    ],
)
@pytest.mark.asyncio
async def test_a_path_that_leaves_the_roots_is_refused(tree: dict[str, Path], path: str) -> None:
    api = _api(tree["root"])

    result = await _call(api, api.app, "http://testserver/mcp/files", path.format(**tree))

    assert _refused(result, tree["root"])


@pytest.mark.asyncio
async def test_a_server_without_roots_refuses_each_path_over_http(
    tree: dict[str, Path],
) -> None:
    api = _api()

    result = await _call(
        api, api.app, "http://testserver/mcp/files", str(tree["root"] / "note.txt")
    )

    assert _refused(result)


@pytest.mark.asyncio
async def test_in_process_and_the_runtime_bridge_accept_an_absolute_path(
    tree: dict[str, Path],
) -> None:
    api = _api()
    note = str(tree["sibling"] / "note.txt")
    async with api.app.router.lifespan_context(api.app):
        async with Client(api.fastmcp.servers["files"]) as client:
            assert (
                await client.call_tool("documents_read", {"path": note})
            ).structured_content == {"path": note}
    runtime_app = api.outputs["fastmcp"].runtime_mounts[0].app

    async def bridged(scope: dict[str, Any], receive: Any, send: Any) -> None:
        state = {**scope.get("state", {}), RUNTIME_BRIDGE_STATE_KEY: RUNTIME_BRIDGE}
        await runtime_app({**scope, "state": state}, receive, send)

    assert (await _call(api, bridged, "http://testserver/", note)).structured_content == {
        "path": note
    }
