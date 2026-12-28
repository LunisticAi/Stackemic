"""Browser client artifacts include application-owned WebMCP exports without manual imports."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from stackemic.runtime.application_service import app_registry
from stackemic.runtime.application_service.file_exports import (
    ADAPTER_APPLICATION_EXPORT_VALUE,
    APPLICATION_EXPORT_VALUE,
)

pytestmark = pytest.mark.integration


@pytest.mark.parametrize("generation", ["sync", "startup"])
def test_development_webmcp_file_is_loaded_before_artifacts(
    tmp_path: Path, generation: str
) -> None:
    (tmp_path / "app.py").write_text(
        "from stackemic import GET, BaseModel, Stack, Stackemic\n"
        "from stackemic.adapters.starlette import StarletteAdapter\n"
        "from stackemic.adapters.webmcp import WebMCPAdapter\n"
        "from stackemic.databases import SQLite\n"
        "class Item(Stack(BaseModel)):\n"
        "    @GET('ping')\n"
        "    def ping(self) -> dict[str, bool]:\n"
        "        return {'ok': True}\n"
        "api = Stackemic('browser-test', stacks=[Item], database=SQLite('test.db'), "
        "adapters=[StarletteAdapter(), WebMCPAdapter()], project_root='.', mode='dev', "
        "schema_management={'mode': 'bootstrap'})\n"
        "app = api.app\n",
        encoding="utf-8",
    )
    (tmp_path / "webmcp.py").write_text(
        "from app import api\nwebmcp = api.webmcp.surface('admin', endpoints=['Item.ping'])\n",
        encoding="utf-8",
    )
    script = (
        "import json\n"
        "from pathlib import Path\n"
        "from app import api\n"
        "from stackemic.runtime.codegen.catalog.cache import get_project_cache_dir_by_key\n"
        "stale = get_project_cache_dir_by_key('browser-test') / 'stackemic.artifacts.json'\n"
        "stale.parent.mkdir(parents=True, exist_ok=True)\n"
        "stale.write_text('{}', encoding='utf-8')\n"
        + (
            "from stackemic.tooling.testing.helpers import LifespanTestClient\n"
            "with LifespanTestClient(api.app):\n"
            "    pass\n"
            "path = get_project_cache_dir_by_key('browser-test') / 'stackemic.artifacts.json'\n"
            if generation == "startup"
            else "path = Path(api.sync()['artifacts'])\napi.sync()\n"
        )
        + "payload = json.loads(path.read_text(encoding='utf-8'))\n"
        "tools = payload['client_surfaces']['webmcp']['surfaces']['admin']['tools']\n"
        "assert len(tools) == 1, tools\n"
        "assert tools[0]['endpoint_id'] in payload['endpoints']\n"
        "assert api.webmcp.surface('other', endpoints=[]).name == 'other'\n"
    )
    environment = os.environ.copy()
    environment["STACKEMIC_CACHE_DIR"] = str(tmp_path / "cache")
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=tmp_path,
        env=environment,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize("generation", ["sync", "startup"])
def test_installed_webmcp_export_is_loaded_before_artifacts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, generation: str
) -> None:
    project = tmp_path / "installed"
    project.mkdir()
    (project / "app.py").write_text(
        "from stackemic import GET, BaseModel, Stack, Stackemic\n"
        "from stackemic.adapters.starlette import StarletteAdapter\n"
        "from stackemic.adapters.webmcp import WebMCPAdapter\n"
        "from stackemic.databases import SQLite\n"
        "class Item(Stack(BaseModel)):\n"
        "    @GET('ping')\n"
        "    def ping(self) -> dict[str, bool]:\n"
        "        return {'ok': True}\n"
        "api = Stackemic('installed-browser-test', stacks=[Item], "
        "database=SQLite('test.db'), adapters=[StarletteAdapter(), WebMCPAdapter()], "
        "project_root='.', mode='dev', schema_management={'mode': 'bootstrap'})\n"
        "app = api.app\n",
        encoding="utf-8",
    )
    (project / "webmcp.py").write_text(
        "from app import api\nwebmcp = api.webmcp.surface('admin', endpoints=['Item.ping'])\n",
        encoding="utf-8",
    )

    class EditableDistribution:
        metadata = {"Name": "installed-browser-test"}
        version = "1.0"
        _path = project / "installed-browser-test-1.0.dist-info"

        def read_text(self, filename: str) -> str | None:
            if filename == "direct_url.json":
                return json.dumps({"dir_info": {"editable": True}, "url": project.as_uri()})
            return None

    distribution = EditableDistribution()
    app_entry = SimpleNamespace(
        name="installed-browser-test", value=APPLICATION_EXPORT_VALUE, dist=distribution
    )
    surface_entry = SimpleNamespace(
        name="22-installed-browser-test.webmcp",
        value=ADAPTER_APPLICATION_EXPORT_VALUE,
        dist=distribution,
    )
    monkeypatch.setattr(app_registry, "_iter_app_entry_points", lambda: iter((app_entry,)))
    monkeypatch.setattr(
        app_registry, "_iter_adapter_application_entry_points", lambda: iter((surface_entry,))
    )
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.chdir(project)
    api = app_registry.resolve_app("installed-browser-test")
    if generation == "startup":
        from stackemic.runtime.codegen.catalog.cache import get_project_cache_dir_by_key
        from stackemic.tooling.testing.helpers import LifespanTestClient

        with LifespanTestClient(api.app):
            pass
        path = get_project_cache_dir_by_key(api.project_key) / "stackemic.artifacts.json"
    else:
        path = Path(api.sync()["artifacts"])
    payload = json.loads(path.read_text(encoding="utf-8"))
    tools = payload["client_surfaces"]["webmcp"]["surfaces"]["admin"]["tools"]
    assert len(tools) == 1
    assert {export.interface_name for export in api.adapter_application_exports} == {"webmcp"}
    regenerated = json.loads(Path(api.sync()["artifacts"]).read_text(encoding="utf-8"))
    assert regenerated["client_surfaces"]["webmcp"] == payload["client_surfaces"]["webmcp"]


def test_invalid_development_webmcp_file_fails_before_cache_is_written(tmp_path: Path) -> None:
    (tmp_path / "app.py").write_text(
        "from stackemic import GET, BaseModel, Stack, Stackemic\n"
        "from stackemic.adapters.starlette import StarletteAdapter\n"
        "from stackemic.adapters.webmcp import WebMCPAdapter\n"
        "from stackemic.databases import SQLite\n"
        "class Item(Stack(BaseModel)):\n"
        "    @GET('ping')\n"
        "    def ping(self) -> dict[str, bool]:\n"
        "        return {'ok': True}\n"
        "api = Stackemic('broken-browser-test', stacks=[Item], "
        "adapters=[StarletteAdapter(), WebMCPAdapter()], "
        "database=SQLite('test.db'), project_root='.', mode='dev')\n"
        "app = api.app\n",
        encoding="utf-8",
    )
    (tmp_path / "webmcp.py").write_text("from app import api\n", encoding="utf-8")
    script = (
        "from app import api\n"
        "from stackemic.runtime.codegen.catalog.cache import get_project_cache_dir_by_key\n"
        "try:\n"
        "    api.sync()\n"
        "except ValueError as exc:\n"
        "    assert 'contains no registered surfaces' in str(exc), str(exc)\n"
        "else:\n"
        "    raise AssertionError('invalid WebMCP file was accepted')\n"
        "assert not (get_project_cache_dir_by_key('broken-browser-test') / "
        "'stackemic.artifacts.json').exists()\n"
    )
    environment = os.environ.copy()
    environment["STACKEMIC_CACHE_DIR"] = str(tmp_path / "cache")
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=tmp_path,
        env=environment,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0, result.stdout + result.stderr
