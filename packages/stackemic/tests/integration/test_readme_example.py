"""The README shows one application. These tests run exactly that code."""

from __future__ import annotations

import importlib.util
import re
from pathlib import Path

import pytest
from fastmcp import Client
from starlette.testclient import TestClient

ROOT = Path(__file__).resolve().parents[4]


@pytest.fixture
def readme_app(tmp_path, monkeypatch):
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    source = re.search(r'```python title="app\.py"\n(.*?)```', readme, re.DOTALL)
    assert source is not None
    path = tmp_path / "app.py"
    path.write_text(source.group(1), encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("STACKEMIC_HOME", str(tmp_path / "home"))
    spec = importlib.util.spec_from_file_location("readme_app", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(__import__("sys").modules, "readme_app", module)
    spec.loader.exec_module(module)
    return module


def test_the_readme_requests_work(readme_app) -> None:
    with TestClient(readme_app.app) as client:
        created = client.post("/api/tasks", json={"title": "Water the plants"})
        completed = client.post("/api/tasks/complete", json={"id": 1})
        done = client.get("/api/tasks", params={"done": "true"})
        missing = client.post("/api/tasks/complete", json={"id": 2})

    assert created.is_success and completed.is_success
    assert [(task["title"], task["done"]) for task in done.json()] == [("Water the plants", True)]
    assert missing.status_code == 404


@pytest.mark.asyncio
async def test_the_readme_names_the_mcp_tools(readme_app) -> None:
    server = readme_app.api.fastmcp.server("tasks", endpoints=["Task.*"], access="public")
    async with Client(server) as client:
        tools = {tool.name for tool in await client.list_tools()}

    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert tools == {"task_post", "task_get", "task_complete"}
    assert all(f"`{name}`" in readme for name in tools)
