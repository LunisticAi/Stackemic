"""Named generated clients: file loading, per-client artifacts and the clients index."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.integration

APP_SOURCE = (
    "from stackemic import GET, BaseModel, Stack, Stackemic\n"
    "from stackemic.adapters.starlette import StarletteAdapter\n"
    "from stackemic.databases import SQLite\n"
    "class Item(Stack(BaseModel)):\n"
    "    @GET('ping')\n"
    "    def ping(self) -> dict[str, bool]:\n"
    "        return {'ok': True}\n"
    "class Other(Stack(BaseModel)):\n"
    "    @GET('pong')\n"
    "    def pong(self) -> dict[str, bool]:\n"
    "        return {'ok': True}\n"
    "api = Stackemic('clients-test', stacks=[Item, Other], database=SQLite('test.db'), "
    "adapters=[StarletteAdapter()], project_root='.', mode='dev', "
    "schema_management={'mode': 'bootstrap'})\n"
    "app = api.app\n"
)


def _run(project: Path, script: str, cache: Path) -> subprocess.CompletedProcess[str]:
    environment = os.environ.copy()
    environment["STACKEMIC_CACHE_DIR"] = str(cache)
    return subprocess.run(
        [sys.executable, "-c", script],
        cwd=project,
        env=environment,
        capture_output=True,
        text=True,
        timeout=120,
    )


def _project(tmp_path: Path, clients_source: str | None) -> Path:
    (tmp_path / "app.py").write_text(APP_SOURCE, encoding="utf-8")
    if clients_source is not None:
        (tmp_path / "clients.py").write_text(clients_source, encoding="utf-8")
    return tmp_path


def test_clients_py_is_loaded_by_sync(tmp_path: Path) -> None:
    project = _project(
        tmp_path,
        "from app import api\nbrowser = api.clients.client('browser', endpoints=['Item.*'])\n",
    )
    script = (
        "from app import api\n"
        "api.sync()\n"
        "assert [client.name for client in api.clients.definitions()] == ['browser']\n"
        "api.sync()\n"
        "assert len(api.clients.definitions()) == 1\n"
    )

    result = _run(project, script, tmp_path / "cache")

    assert result.returncode == 0, result.stdout + result.stderr


def test_clients_py_without_client_fails(tmp_path: Path) -> None:
    project = _project(tmp_path, "from app import api\n")

    result = _run(project, "from app import api\napi.sync()\n", tmp_path / "cache")

    assert result.returncode != 0
    assert "contains no registered clients" in result.stderr


CLIENTS_SOURCE = (
    "from app import api\nbrowser = api.clients.client('browser', endpoints=['Item.*'])\n"
)


def _sync_script(body: str) -> str:
    return (
        "import json\n"
        "from pathlib import Path\n"
        "from app import api\n"
        "result = api.sync()\n"
        "cache = Path(result['cache_dir'])\n"
        "index = json.loads((cache / 'clients.json').read_text())\n" + body
    )


def test_sync_without_clients_writes_default_index(tmp_path: Path) -> None:
    project = _project(tmp_path, None)
    script = _sync_script(
        "assert index == {'version': 1, 'default': 'clients-test', "
        "'clients': {'clients-test': 'stackemic.artifacts.json'}}, index\n"
        "assert result['clients'] == {'clients-test': str(cache / 'stackemic.artifacts.json')}\n"
        "assert not (cache / 'clients').exists()\n"
    )

    result = _run(project, script, tmp_path / "cache")

    assert result.returncode == 0, result.stdout + result.stderr


def test_sync_writes_named_client_artifact(tmp_path: Path) -> None:
    project = _project(tmp_path, CLIENTS_SOURCE)
    script = _sync_script(
        "assert index['default'] == 'clients-test'\n"
        "assert index['clients'] == {'clients-test': 'stackemic.artifacts.json', "
        "'browser': 'clients/browser.artifacts.json'}, index\n"
        "full = json.loads((cache / 'stackemic.artifacts.json').read_text())\n"
        "browser = json.loads((cache / 'clients/browser.artifacts.json').read_text())\n"
        "assert set(full['endpoints']) == {'Item_ping', 'Other_pong'}, full['endpoints'].keys()\n"
        "assert set(browser['endpoints']) == {'Item_ping'}, browser['endpoints'].keys()\n"
        "assert browser['etag'] != full['etag']\n"
        "assert result['clients']['browser'] == str(cache / 'clients/browser.artifacts.json')\n"
    )

    result = _run(project, script, tmp_path / "cache")

    assert result.returncode == 0, result.stdout + result.stderr


def test_named_client_file_unchanged_when_unselected_route_changes(tmp_path: Path) -> None:
    project = _project(tmp_path, CLIENTS_SOURCE)
    first = _sync_script(
        "path = cache / 'clients/browser.artifacts.json'\n"
        "Path('first.txt').write_text(path.read_text() + '\\n' + str(path.stat().st_mtime_ns))\n"
    )
    second = _sync_script(
        "path = cache / 'clients/browser.artifacts.json'\n"
        "Path('second.txt').write_text(path.read_text() + '\\n' + str(path.stat().st_mtime_ns))\n"
    )
    assert _run(project, first, tmp_path / "cache").returncode == 0
    source = (project / "app.py").read_text(encoding="utf-8")
    (project / "app.py").write_text(
        source.replace(
            "def pong(self) -> dict[str, bool]:",
            'def pong(self) -> dict[str, bool]:\n        """Changed."""',
        ),
        encoding="utf-8",
    )

    result = _run(project, second, tmp_path / "cache")

    assert result.returncode == 0, result.stdout + result.stderr
    assert (project / "first.txt").read_text() == (project / "second.txt").read_text()


def test_removed_client_file_is_deleted(tmp_path: Path) -> None:
    project = _project(tmp_path, CLIENTS_SOURCE)
    assert _run(project, _sync_script("pass\n"), tmp_path / "cache").returncode == 0
    (project / "clients.py").unlink()
    script = _sync_script(
        "assert not (cache / 'clients/browser.artifacts.json').exists()\n"
        "assert list(index['clients']) == ['clients-test']\n"
    )

    result = _run(project, script, tmp_path / "cache")

    assert result.returncode == 0, result.stdout + result.stderr


def test_client_named_like_app_replaces_default(tmp_path: Path) -> None:
    project = _project(
        tmp_path,
        "from app import api\napi.clients.client(endpoints=['Other.*'])\n",
    )
    script = _sync_script(
        "assert index['clients']['clients-test'] == 'clients/clients-test.artifacts.json'\n"
        "default = json.loads((cache / index['clients'][index['default']]).read_text())\n"
        "assert set(default['endpoints']) == {'Other_pong'}\n"
    )

    result = _run(project, script, tmp_path / "cache")

    assert result.returncode == 0, result.stdout + result.stderr


def test_sync_writes_customized_client_method(tmp_path: Path) -> None:
    project = _project(
        tmp_path,
        "from app import api\n"
        "browser = api.clients.client('browser', endpoints={'Item.ping': {'name': 'check', 'summary': 'Check.'}})\n",
    )
    script = _sync_script(
        "browser = json.loads((cache / 'clients/browser.artifacts.json').read_text())\n"
        "full = json.loads((cache / 'stackemic.artifacts.json').read_text())\n"
        "(stack,) = browser['stacks'].values()\n"
        "assert list(stack['methods']) == ['check'], stack['methods']\n"
        "assert browser['endpoints']['Item_ping']['summary'] == 'Check.'\n"
        "assert browser['endpoints']['Item_ping']['related_methods'][0]['method_name'] == 'check'\n"
        "assert any('ping' in s['methods'] for s in full['stacks'].values())\n"
    )

    result = _run(project, script, tmp_path / "cache")

    assert result.returncode == 0, result.stdout + result.stderr


def test_named_client_keeps_only_the_webmcp_tools_of_its_endpoints(tmp_path: Path) -> None:
    project = _project(tmp_path, CLIENTS_SOURCE)
    source = (project / "app.py").read_text(encoding="utf-8")
    (project / "app.py").write_text(
        source.replace(
            "from stackemic.databases import SQLite\n",
            "from stackemic.databases import SQLite\n"
            "from stackemic.adapters.webmcp import WebMCPAdapter\n",
        ).replace(
            "adapters=[StarletteAdapter()]", "adapters=[StarletteAdapter(), WebMCPAdapter()]"
        ),
        encoding="utf-8",
    )
    (project / "webmcp.py").write_text(
        "from app import api\n"
        "admin = api.webmcp.surface('admin', endpoints=['Item.ping', 'Other.pong'])\n"
        "other = api.webmcp.surface('other', endpoints=['Other.pong'])\n",
        encoding="utf-8",
    )
    script = _sync_script(
        "full = json.loads((cache / 'stackemic.artifacts.json').read_text())\n"
        "browser = json.loads((cache / 'clients/browser.artifacts.json').read_text())\n"
        "full_surfaces = full['client_surfaces']['webmcp']['surfaces']\n"
        "assert set(full_surfaces) == {'admin', 'other'}, full_surfaces\n"
        "surfaces = browser['client_surfaces']['webmcp']['surfaces']\n"
        "assert set(surfaces) == {'admin'}, surfaces\n"
        "assert [tool['endpoint_id'] for tool in surfaces['admin']['tools']] == ['Item_ping']\n"
    )

    result = _run(project, script, tmp_path / "cache")

    assert result.returncode == 0, result.stdout + result.stderr
