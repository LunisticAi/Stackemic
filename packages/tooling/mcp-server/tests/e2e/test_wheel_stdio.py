from __future__ import annotations

import os
import shutil
import stat
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest
import toon_format
from fastmcp import Client
from fastmcp.client.transports import StdioTransport
from mcp.types import ResourceLink
from stackemic.runtime.application_service.file_exports import (
    APPLICATION_EXPORT_VALUE,
    application_payload_key,
)
from stackemic.runtime.codegen.catalog.runtime_registry import register_runtime_instance

_TIMEOUT_SECONDS = 180


def _decode_tool_result(result: object) -> dict[str, object]:
    content = result.content  # type: ignore[attr-defined]
    assert len(content) == 1
    assert content[0].type == "text"
    return toon_format.decode(content[0].text)


def _clean_build_state(project: Path) -> None:
    candidates = [project / "build", *project.joinpath("src").glob("*.egg-info")]
    for candidate in candidates:
        if not os.path.lexists(candidate):
            continue
        candidate_stat = os.lstat(candidate)
        if stat.S_ISLNK(candidate_stat.st_mode) or not stat.S_ISDIR(candidate_stat.st_mode):
            raise AssertionError(f"unsafe build path: {candidate}")
        shutil.rmtree(candidate)


def _build_wheel(project: Path, dist: Path, env: dict[str, str]) -> Path:
    _clean_build_state(project)
    result = subprocess.run(
        [sys.executable, "-m", "build", "--wheel", "--outdir", str(dist)],
        cwd=project,
        capture_output=True,
        text=True,
        env=env,
        timeout=_TIMEOUT_SECONDS,
    )
    _clean_build_state(project)
    if result.returncode != 0:
        raise AssertionError(
            f"wheel build failed for {project}\nstdout: {result.stdout}\nstderr: {result.stderr}"
        )
    with (project / "pyproject.toml").open("rb") as handle:
        distribution = str(tomllib.load(handle)["project"]["name"])
    normalized_name = distribution.replace("-", "_")
    matches = sorted(dist.glob(f"{normalized_name}-*.whl"))
    if not matches:
        raise AssertionError(f"wheel was not produced for {project}")
    return matches[-1]


def _install_runtime_fixture(python: Path, app_name: str, env: dict[str, str]) -> None:
    discovered = subprocess.run(
        [
            str(python),
            "-c",
            "import sysconfig; print(sysconfig.get_paths()['purelib'])",
        ],
        capture_output=True,
        text=True,
        env=env,
        timeout=_TIMEOUT_SECONDS,
    )
    assert discovered.returncode == 0, discovered.stderr
    site_packages = Path(discovered.stdout.strip())
    payload_key = application_payload_key("stackemic-mcp-runtime-fixture", app_name)
    payload = site_packages / "_stackemic_applications" / payload_key
    payload.mkdir(parents=True)
    (payload / "app.py").write_text(
        f"""from stackemic import BaseModel, GET, Stack, Stackemic
from stackemic.adapters.fastmcp import FastMCPAdapter
from stackemic.databases import SQLite


class Health(Stack(BaseModel)):
    @GET("ping")
    def ping(self) -> dict[str, object]:
        return {{"ok": True, "rows": [{{"id": 1}}, {{"id": 2}}]}}


def create_app():
    application = Stackemic(
        {app_name!r},
        stacks=[Health],
        database=SQLite(),
        adapters=[FastMCPAdapter()],
        mode="prod",
        runtime_tools=None,
        policy_defaults={{"auth": {{"enabled": False, "required": False}}}},
    )
    application.fastmcp.server(
        "default",
        transports=("stdio", "streamable-http"),
        endpoints={{
            "Health.ping": {{
                "tool_content": {{
                    "decomposition": "always",
                    "array_page_size": 1,
                }},
            }},
        }},
        access="public",
    )
    return application


api = create_app()
""",
        encoding="utf-8",
    )
    dist_info = site_packages / "stackemic_mcp_runtime_fixture-1.0.dist-info"
    dist_info.mkdir()
    (dist_info / "METADATA").write_text(
        "Metadata-Version: 2.1\nName: stackemic-mcp-runtime-fixture\nVersion: 1.0\n",
        encoding="utf-8",
    )
    (dist_info / "entry_points.txt").write_text(
        f"[stackemic.apps]\n{app_name} = {APPLICATION_EXPORT_VALUE}\n",
        encoding="utf-8",
    )
    (dist_info / "RECORD").write_text(
        f"_stackemic_applications/{payload_key}/app.py,,\n"
        "stackemic_mcp_runtime_fixture-1.0.dist-info/METADATA,,\n"
        "stackemic_mcp_runtime_fixture-1.0.dist-info/entry_points.txt,,\n"
        "stackemic_mcp_runtime_fixture-1.0.dist-info/RECORD,,\n",
        encoding="utf-8",
    )


def _create_runtime_venv(
    path: Path,
    *,
    wheels: list[Path],
    dist: Path,
    env: dict[str, str],
) -> Path:
    created = subprocess.run(
        [sys.executable, "-m", "venv", str(path)],
        capture_output=True,
        text=True,
        env=env,
        timeout=_TIMEOUT_SECONDS,
    )
    assert created.returncode == 0, created.stderr
    python = path / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    installed = subprocess.run(
        [
            str(python),
            "-m",
            "pip",
            "install",
            "--find-links",
            str(dist),
            *map(str, wheels),
        ],
        capture_output=True,
        text=True,
        env=env,
        timeout=_TIMEOUT_SECONDS,
    )
    assert installed.returncode == 0, installed.stderr
    return python


@pytest.mark.e2e
@pytest.mark.asyncio
async def test_clean_wheel_runs_real_stdio_fastmcp_client(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = Path(__file__).resolve().parents[5]
    dist = tmp_path / "dist"
    dist.mkdir()
    clean_env = os.environ.copy()
    clean_env.pop("PYTHONPATH", None)
    projects = (
        root / "packages/stackemic",
        root / "packages/adapters/fastmcp/relay",
        root / "packages/adapters/fastmcp",
        root / "packages/tooling/mcp-server",
    )
    wheels = [_build_wheel(project, dist, clean_env) for project in projects]

    mcp_venv = tmp_path / "mcp-venv"
    mcp_python = _create_runtime_venv(
        mcp_venv,
        wheels=wheels,
        dist=dist,
        env=clean_env,
    )
    app_name = f"mcp-fixture-{tmp_path.name}"

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    clean_env["XDG_CONFIG_HOME"] = str(tmp_path / "trust-config")
    subprocess.run(
        [
            str(mcp_venv / ("Scripts/stackemic.exe" if os.name == "nt" else "bin/stackemic")),
            "trust",
            "add",
            str(workspace),
        ],
        env=clean_env,
        check=True,
        timeout=120,
    )
    project_python = _create_runtime_venv(
        workspace / ".venv",
        wheels=wheels,
        dist=dist,
        env=clean_env,
    )
    isolated_contract = subprocess.run(
        [
            str(project_python),
            "-c",
            (
                "import importlib.metadata, importlib.util; "
                "assert not importlib.metadata.entry_points(group='stackemic.default_adapters'); "
                "assert importlib.util.find_spec('stackemic.adapters.starlette') is None"
            ),
        ],
        capture_output=True,
        text=True,
        env=clean_env,
        timeout=_TIMEOUT_SECONDS,
    )
    assert isolated_contract.returncode == 0, isolated_contract.stderr
    _install_runtime_fixture(project_python, app_name, clean_env)
    (workspace / "pyproject.toml").write_text(
        (
            "[project]\n"
            "name = 'stackemic-mcp-workspace-fixture'\n"
            "version = '1.0.0'\n"
            "dependencies = ['stackemic>=0.3,<0.4']\n\n"
            "[project.entry-points.'stackemic.apps']\n"
            f"{app_name!r} = '{APPLICATION_EXPORT_VALUE}'\n"
        ),
        encoding="utf-8",
    )
    (workspace / "app.py").write_text(
        (
            "from stackemic import BaseModel, GET, Stack\n\n"
            "class User(Stack(BaseModel)):\n"
            "    @GET\n"
            "    def list(self) -> list[object]:\n"
            "        return []\n"
        ),
        encoding="utf-8",
    )
    command = mcp_venv / ("Scripts/stackemic-mcp.exe" if os.name == "nt" else "bin/stackemic-mcp")
    clean_env["STACKEMIC_CACHE_DIR"] = str(tmp_path / "cache")
    transport = StdioTransport(
        command=str(command),
        args=["--project-root", str(workspace), "--enable-runtime-control"],
        env=clean_env,
        cwd=str(workspace),
    )

    started = None
    stopped = None
    cache_only_status = None
    installed_tools = None
    installed_ping = None
    installed_snapshot = None
    installed_templates = None
    async with Client(transport, timeout=45) as client:
        assert isinstance(client, Client)
        tools = {tool.name for tool in await client.list_tools()}
        resources = {str(resource.uri) for resource in await client.list_resources()}
        resource_templates = {
            str(getattr(resource, "uri_template", ""))
            for resource in await client.list_resource_templates()
        }
        projects = _decode_tool_result(await client.call_tool("projects_list", {}))
        project_id = projects["items"][0]["project_id"]
        project = await client.call_tool("projects_get", {"project_id": project_id})
        selected_project = await client.call_tool(
            "project_inspect", {"project_id": project_id, "paths": ["app.py"]}
        )
        result = await client.call_tool(
            "project_explain_endpoint",
            {"endpoint_id": "User.list", "paths": ["app.py"]},
        )
        apps = await client.call_tool("runtime_apps", {})
        try:
            started = await client.call_tool("runtime_start", {"app_name": app_name})
            second_start = await client.call_tool("runtime_start", {"app_name": app_name})
            installed_command = (
                workspace
                / ".venv"
                / ("Scripts/stackemic-fastmcp.exe" if os.name == "nt" else "bin/stackemic-fastmcp")
            )
            installed_transport = StdioTransport(
                command=str(installed_command),
                args=["--app", app_name, "--server", "default"],
                env=clean_env,
                cwd=str(workspace),
            )
            async with Client(installed_transport, timeout=45) as installed_client:
                installed_tools = {tool.name for tool in await installed_client.list_tools()}
                installed_templates = {
                    str(template.uri_template)
                    for template in await installed_client.list_resource_templates()
                }
                installed_ping = await installed_client.call_tool("health_ping", {})
                installed_link = next(
                    item for item in installed_ping.content if isinstance(item, ResourceLink)
                )
                installed_snapshot = await installed_client.read_resource(
                    f"{installed_link.uri}?path=%2Frows&page=2"
                )
            status = await client.call_tool("runtime_status", {"app_name": app_name})
            instances = await client.call_tool("runtime_instances", {"query": app_name})
            logs = await client.call_tool("runtime_logs", {"app_name": app_name, "limit": 20})
            debug = await client.call_tool("runtime_debug", {"app_name": app_name})
            restarted = await client.call_tool("runtime_restart", {"app_name": app_name})
            restarted_data = _decode_tool_result(restarted)
            monkeypatch.setenv("STACKEMIC_CACHE_DIR", clean_env["STACKEMIC_CACHE_DIR"])
            register_runtime_instance(
                project_key="mcp-e2e-cache-only",
                app_name=app_name,
                project_root=str(workspace),
                origin="http://127.0.0.1:1",
                pid=int(restarted_data["started"]["pid"]),  # type: ignore[index]
            )
        finally:
            if started is not None:
                manifest = workspace / "pyproject.toml"
                hidden_manifest = workspace / "pyproject.toml.disabled"
                manifest.replace(hidden_manifest)
                try:
                    cache_only_status = await client.call_tool(
                        "runtime_status", {"app_name": app_name}
                    )
                    stopped = await client.call_tool("runtime_stop", {"app_name": app_name})
                finally:
                    hidden_manifest.replace(manifest)
        post_stop = await client.call_tool("runtime_status", {"app_name": app_name})

    assert tools == {
        "project_explain_endpoint",
        "project_graph_item",
        "project_graph_page",
        "project_graph_search",
        "project_inspect",
        "project_validate",
        "projects_get",
        "projects_list",
        "runtime_apps",
        "runtime_debug",
        "runtime_instances",
        "runtime_logs",
        "runtime_restart",
        "runtime_start",
        "runtime_status",
        "runtime_stop",
    }
    assert resources == {
        "stackemic://project/graph",
        "stackemic://project/graph/manifest",
    }
    assert resource_templates == {
        "stackemic://project/graph/{project_id}",
        "stackemic://project/graph/manifest/{project_id}",
        "stackemic://tool-results/{snapshot_id}{?path,page,page_size}",
    }
    assert _decode_tool_result(project)["project_id"] == project_id
    assert _decode_tool_result(selected_project)["project"]["project_id"] == project_id
    assert _decode_tool_result(result)["endpoint"]["id"] == "User.list"
    apps_data = _decode_tool_result(apps)
    assert app_name not in apps_data["installed"]
    assert app_name in apps_data["workspace"]
    assert app_name in apps_data["known"]
    assert app_name in apps_data["launchable"]
    assert started is not None
    assert stopped is not None
    assert cache_only_status is not None
    assert installed_tools == {"health_ping"}
    assert installed_templates == {"stackemic://tool-results/{snapshot_id}{?path,page,page_size}"}
    assert installed_ping is not None
    assert installed_ping.structured_content is not None
    assert installed_ping.structured_content["kind"] == "stackemic.tool_result_snapshot"
    assert installed_ping.structured_content["root"] == {
        "ok": True,
        "rows": {"type": "array", "count": 2, "path": "/rows"},
    }
    assert installed_snapshot is not None
    assert toon_format.decode(installed_snapshot[0].text)["value"] == [
        {
            "type": "object",
            "count": 1,
            "path": "/rows/1",
            "resource_uri": f"{installed_link.uri}?path=%2Frows%2F1",
        }
    ]
    started_data = _decode_tool_result(started)
    stopped_data = _decode_tool_result(stopped)
    assert started_data["application"] == app_name
    assert _decode_tool_result(second_start)["runtime_id"] == started_data["runtime_id"]
    assert _decode_tool_result(second_start)["pid"] == started_data["pid"]
    assert _decode_tool_result(status)["status"] == "active"
    assert isinstance(_decode_tool_result(instances)["items"], list)
    logs_data = _decode_tool_result(logs)
    assert logs_data["application"] == app_name
    assert "lines" not in logs_data
    assert "text" not in logs_data
    assert isinstance(logs_data["records"], list)
    assert logs_data["stream"]["schema"] == "runtime-log.v1"
    assert logs_data["stream"]["source"] == "service.log"
    assert "next_cursor" in logs_data["stream"]
    assert "snapshot" in logs_data["stream"]
    assert _decode_tool_result(debug)["status"]["status"] == "active"
    assert _decode_tool_result(restarted)["application"] == app_name
    assert _decode_tool_result(restarted)["started"]["status"] == "ready"
    assert _decode_tool_result(cache_only_status)["status"] == "active"
    assert stopped_data["status"] == "stopped"
    assert _decode_tool_result(post_stop)["status"] == "absent"
    assert _decode_tool_result(post_stop)["endpoint_available"] is False
    assert _decode_tool_result(post_stop)["lock_held"] is False

    smoked = subprocess.run(
        [
            str(mcp_python),
            str(root / "packages/tooling/mcp-server/scripts/smoke_installed.py"),
            "--command",
            str(command),
            "--workspace",
            str(workspace),
        ],
        capture_output=True,
        text=True,
        env=clean_env,
        timeout=_TIMEOUT_SECONDS,
    )
    assert smoked.returncode == 0, smoked.stderr
