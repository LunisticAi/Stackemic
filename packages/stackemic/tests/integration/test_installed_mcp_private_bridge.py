from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import shutil
import sys
import time
from pathlib import Path

import httpx
import psutil
import pytest
from fastmcp import Client
from fastmcp.client.messages import MessageHandler
from fastmcp.client.transports import StdioTransport, StreamableHttpTransport
from mcp.types import Implementation, Root
from stackemic.runtime.application_service import (
    ApplicationRuntimeClient,
    disable_application_runtime,
    enable_application_runtime,
    stop_application_runtime,
)
from stackemic.runtime.application_service.file_exports import (
    ADAPTER_APPLICATION_EXPORT_VALUE,
    APPLICATION_EXPORT_VALUE,
    application_payload_key,
)
from stackemic.runtime.application_service.paths import client_log_file, runtime_home
from stackemic.security.redaction import redact_credentials
from toon_format import decode as decode_toon

from tools.test_runtime_isolation import use_account_runtime_root


def _install_fixture_distribution(
    tmp_path: Path,
    *,
    accept_runtime_principal: bool = False,
) -> tuple[Path, dict[str, str], str]:
    count_file = tmp_path / "factory-count.txt"
    fixture_identity = f"{tmp_path}:{os.getpid()}:{time.time_ns()}"
    app_name = (
        "protected-mcp-fixture-" + hashlib.sha256(fixture_identity.encode("utf-8")).hexdigest()[:12]
    )
    payload_key = application_payload_key("stackemic-protected-mcp-fixture", app_name)
    payload = tmp_path / "_stackemic_applications" / payload_key
    payload.mkdir(parents=True)
    module = payload / "app.py"
    module.write_text(
        """
import asyncio
import json
import os
from pathlib import Path
from types import SimpleNamespace

from stackemic import BaseModel, GET, POST, Session, Stack, Stackemic
from stackemic.core.errors import PermissionDeniedError
from stackemic.adapters.sdk import runtime_invocation_capability
from stackemic.tooling.testing.helpers import testing_database_for
from stackemic.adapters.fastmcp import FastMCPAdapter

COUNT_FILE = Path(os.environ["STACKEMIC_TEST_FACTORY_COUNT_FILE"])
ACCEPT_RUNTIME = os.environ.get("STACKEMIC_TEST_ACCEPT_RUNTIME_PRINCIPAL") == "1"

def protected_payload(context, *, kind, value):
    capability = runtime_invocation_capability(context.request)
    return {
        "principal": str(context.current_user.id),
        "transport": "installed-stdio",
        "mcp_transport": context.plugins.mcp.transport,
        "kind": kind,
        "value": value,
        "request_id": context.plugins.mcp.session.request_id,
        "runtime_request_id": capability.request_id if capability is not None else None,
        "session_id": context.plugins.mcp.session.id,
        "client_id": context.plugins.mcp.client_id,
        "roots": list(context.plugins.mcp.roots),
        "workspace_path": context.plugins.mcp.session.workspace_path,
        "runtime_token_visible": (
            "x-stackemic-runtime-token" in context.request.headers
        ),
        "inherited_application_context": [
            key
            for key in (
                "STACKEMIC_APPLICATION_CONTEXT_FILE",
                "STACKEMIC_APPLICATION_CONTEXT_FD",
            )
            if os.environ.get(key)
        ],
    }

class Status(Stack(BaseModel)):
    @POST("service-info")
    def service_info(self) -> dict[str, object]:
        return protected_payload(self, kind="tool", value="service-info")

    @GET("records/{record_id}")
    def record(self, record_id: str) -> dict[str, object]:
        return protected_payload(self, kind="resource", value=record_id)

    @POST("build-prompt")
    def build_prompt(self, topic: str) -> str:
        return json.dumps(
            protected_payload(self, kind="prompt", value=topic),
            sort_keys=True,
        )

class Workspace(Stack(BaseModel)):
    __tablename__ = "installed_mcp_workspaces"

    workspace_id: str
    status: str

    @POST("sync")
    async def sync(self) -> dict[str, object]:
        current = self.plugins.mcp.workspaces.current()
        if current is None:
            raise RuntimeError("MCP workspace root is required")
        await asyncio.sleep(8)
        workspace_id = Path(current.workspace_path).name
        Session.add(Workspace(workspace_id=workspace_id, status="ready"))
        state = self.plugins.mcp.session.state
        await state.set("workspace_id", workspace_id)
        state_workspace_id = await state.get("workspace_id")
        return {
            "session_id": state.session_id,
            "workspace_id": workspace_id,
            "workspace_path": current.workspace_path,
            "status": "ready",
            "state_workspace_id": state_workspace_id,
        }

    @GET("workspaces")
    def workspaces(self) -> list[dict[str, str]]:
        return [
            {"workspace_id": row.workspace_id, "status": row.status}
            for row in Session.query(Workspace).order_by(Workspace.workspace_id).all()
        ]

    @POST("session-state")
    async def session_state(self, delete: bool = False) -> dict[str, object]:
        state = self.plugins.mcp.session.state
        before = await state.get("workspace_id")
        if delete:
            await state.delete("workspace_id")
        return {
            "session_id": state.session_id,
            "before": before,
            "after": await state.get("workspace_id"),
        }

def auth_policy(_route, request, _config):
    principals = {
        "Bearer application-token": "application",
        "Bearer application-a-token": "application-a",
        "Bearer application-b-token": "application-b",
    }
    principal = principals.get(request.headers.get("Authorization"))
    if principal is not None:
        request.state.user = SimpleNamespace(id=principal)
        return
    capability = runtime_invocation_capability(request)
    if ACCEPT_RUNTIME and capability is not None:
        request.state.user = SimpleNamespace(id=f"runtime:{capability.app_name}")
        return
    supplied = request.headers.get("Authorization")
    raise PermissionDeniedError(f"application authentication required for {supplied}")

def create_app():
    COUNT_FILE.parent.mkdir(parents=True, exist_ok=True)
    with COUNT_FILE.open("a", encoding="utf-8") as handle:
        handle.write(f"{os.getpid()}\\n")
    application = Stackemic(
        os.environ["STACKEMIC_TEST_APP_NAME"],
        stacks=[Status, Workspace],
        database=testing_database_for([Status, Workspace]),
        adapters=[FastMCPAdapter()],
        request_timeout_seconds=12,
        auth_policy=auth_policy,
        policy_defaults={"auth": {"enabled": True, "required": True}},
    )
    return application


api = create_app()
""".lstrip(),
        encoding="utf-8",
    )
    (payload / "mcp.py").write_text(
        """from app import api, ACCEPT_RUNTIME

mcp = api.fastmcp.server(
    "default",
    endpoints={
        "Status.service_info": {},
        "Workspace.sync": {},
        "Workspace.workspaces": {},
        "Workspace.session_state": {},
        "Status.record": {
            "resource": "stackemic://records/{record_id}",
        },
        "Status.build_prompt": {"prompt": True},
    },
    access="required",
    installed_auth=("runtime-capability" if ACCEPT_RUNTIME else "application-context"),
    transports=("stdio", "streamable-http"),
)
""",
        encoding="utf-8",
    )
    dist_info = tmp_path / "stackemic_protected_mcp_fixture-1.0.dist-info"
    dist_info.mkdir()
    (dist_info / "METADATA").write_text(
        "Metadata-Version: 2.1\nName: stackemic-protected-mcp-fixture\nVersion: 1.0\n",
        encoding="utf-8",
    )
    (dist_info / "entry_points.txt").write_text(
        f"[stackemic.apps]\n{app_name} = {APPLICATION_EXPORT_VALUE}\n"
        f"[stackemic.adapter-applications]\n{len(app_name)}-{app_name}.mcp = {ADAPTER_APPLICATION_EXPORT_VALUE}\n",
        encoding="utf-8",
    )

    def record_entry(relative: str, path: Path) -> str:
        content = path.read_bytes()
        digest = base64.urlsafe_b64encode(hashlib.sha256(content).digest()).decode().rstrip("=")
        return f"{relative},sha256={digest},{len(content)}"

    (dist_info / "RECORD").write_text(
        "\n".join(
            (
                record_entry(
                    f"_stackemic_applications/{payload_key}/app.py",
                    module,
                ),
                record_entry(
                    f"_stackemic_applications/{payload_key}/mcp.py",
                    payload / "mcp.py",
                ),
                record_entry(
                    "stackemic_protected_mcp_fixture-1.0.dist-info/METADATA",
                    dist_info / "METADATA",
                ),
                record_entry(
                    "stackemic_protected_mcp_fixture-1.0.dist-info/entry_points.txt",
                    dist_info / "entry_points.txt",
                ),
                "stackemic_protected_mcp_fixture-1.0.dist-info/RECORD,,",
            )
        )
        + "\n",
        encoding="utf-8",
    )
    existing_pythonpath = os.environ.get("PYTHONPATH", "")
    env = os.environ.copy()
    for key in (
        "STACKEMIC_APPLICATION_CONTEXT_FILE",
        "STACKEMIC_APPLICATION_CONTEXT_FD",
        "STACKEMIC_TEST_ACCEPT_RUNTIME_PRINCIPAL",
    ):
        env.pop(key, None)
    env["PYTHONPATH"] = os.pathsep.join(
        part for part in (str(tmp_path), existing_pythonpath) if part
    )
    env["STACKEMIC_CACHE_DIR"] = str(tmp_path / "stackemic-cache")
    env["STACKEMIC_TEST_FACTORY_COUNT_FILE"] = str(count_file)
    env["STACKEMIC_TEST_APP_NAME"] = app_name
    if accept_runtime_principal:
        env["STACKEMIC_TEST_ACCEPT_RUNTIME_PRINCIPAL"] = "1"
    return count_file, env, app_name


async def _call_protected_tool(
    *,
    app_name: str,
    env: dict[str, str],
    workspace: Path,
    relay_args: tuple[str, ...] = (),
) -> object:
    baseline = set(_stdio_proxy_processes(app_name))
    transport = StdioTransport(
        command="stackemic-fastmcp",
        args=[
            "--app",
            app_name,
            "--server",
            "default",
            *relay_args,
        ],
        env=env,
        cwd=str(workspace),
    )
    owned_processes: dict[tuple[int, float], psutil.Process] = {}
    try:
        async with Client(transport, timeout=45) as client:
            owned_processes.update(_owned_proxy_processes(app_name, baseline))
            assert len(_root_proxy_processes(owned_processes)) == 1
            tools = {tool.name for tool in await client.list_tools()}
            assert tools == {
                "status_service_info",
                "workspace_session_state",
                "workspace_sync",
                "workspace_workspaces",
            }
            return await client.call_tool_mcp("status_service_info", {})
    finally:
        owned_processes.update(_owned_proxy_processes(app_name, baseline))
        try:
            await transport.close()
        finally:
            await asyncio.to_thread(_assert_processes_exited, owned_processes)


async def _read_protected_surfaces(
    client: Client,
) -> dict[str, dict[str, object]]:
    tools = {tool.name for tool in await client.list_tools()}
    templates = {str(template.uri_template) for template in await client.list_resource_templates()}
    prompts = {prompt.name for prompt in await client.list_prompts()}
    assert tools == {
        "status_service_info",
        "workspace_session_state",
        "workspace_sync",
        "workspace_workspaces",
    }
    assert templates == {
        "stackemic://records/{record_id}",
        "stackemic://tool-results/{snapshot_id}{?path,page,page_size}",
    }
    assert prompts == {"status_build_prompt"}

    tool = await client.call_tool("status_service_info", {})
    resources = await client.read_resource("stackemic://records/record-42")
    prompt = await client.get_prompt(
        "status_build_prompt",
        {"topic": "private bridge"},
    )
    return {
        "tool": decode_toon(tool.content[0].text),
        "resource": json.loads(resources[0].text),
        "prompt": json.loads(prompt.messages[0].content.text),
    }


async def _call_denied_surfaces(
    *,
    app_name: str,
    env: dict[str, str],
    workspace: Path,
) -> tuple[str, str, str]:
    baseline = set(_stdio_proxy_processes(app_name))
    transport = StdioTransport(
        command="stackemic-fastmcp",
        args=[
            "--app",
            app_name,
            "--server",
            "default",
        ],
        env=env,
        cwd=str(workspace),
    )
    owned_processes: dict[tuple[int, float], psutil.Process] = {}
    try:
        async with Client(transport, timeout=45) as client:
            owned_processes.update(_owned_proxy_processes(app_name, baseline))
            assert len(_root_proxy_processes(owned_processes)) == 1
            tool = await client.call_tool_mcp("status_service_info", {})

            async def denied(call) -> str:
                try:
                    await call()
                except Exception as exc:
                    return str(exc)
                raise AssertionError("protected MCP surface unexpectedly succeeded")

            resource = await denied(lambda: client.read_resource("stackemic://records/record-42"))
            prompt = await denied(
                lambda: client.get_prompt(
                    "status_build_prompt",
                    {"topic": "private bridge"},
                )
            )
            return str(tool.content), resource, prompt
    finally:
        owned_processes.update(_owned_proxy_processes(app_name, baseline))
        try:
            await transport.close()
        finally:
            await asyncio.to_thread(_assert_processes_exited, owned_processes)


def _cleanup_runtime(client: ApplicationRuntimeClient) -> None:
    receipt = stop_application_runtime(
        client.app_name,
        timeout_seconds=10.0,
        client=client,
    )
    if receipt["status"] != "stopped":
        raise AssertionError(f"runtime cleanup failed: {receipt}")
    if client.home.exists():
        shutil.rmtree(client.home)
    if client.home.exists():
        raise AssertionError(f"runtime home cleanup failed: {client.home}")


def test_runtime_cleanup_uses_proven_stop_before_removing_home(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    home = tmp_path / "runtime-home"
    home.mkdir()
    (home / "service.json").write_text("{}", encoding="utf-8")
    calls: list[tuple[str, float, object]] = []

    class Runtime:
        app_name = "cleanup-fixture"

        def __init__(self) -> None:
            self.home = home

    runtime = Runtime()
    monkeypatch.setattr(
        sys.modules[__name__],
        "stop_application_runtime",
        lambda app_name, *, timeout_seconds, client: (
            calls.append((app_name, timeout_seconds, client)) or {"status": "stopped"}
        ),
    )

    _cleanup_runtime(runtime)

    assert calls == [("cleanup-fixture", 10.0, runtime)]
    assert not home.exists()


def test_runtime_cleanup_keeps_home_when_stop_is_not_proven(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    home = tmp_path / "runtime-home"
    home.mkdir()

    class Runtime:
        app_name = "cleanup-fixture"

        def __init__(self) -> None:
            self.home = home

    monkeypatch.setattr(
        sys.modules[__name__],
        "stop_application_runtime",
        lambda *args, **kwargs: {"status": "failed"},
    )

    with pytest.raises(AssertionError, match="runtime cleanup failed"):
        _cleanup_runtime(Runtime())

    assert home.exists()


def test_failure_diagnostics_redact_runtime_and_application_credentials(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_account_runtime_root(monkeypatch, tmp_path / "os-home")
    app_name = "diagnostic-fixture"
    home = runtime_home(app_name)
    home.mkdir(mode=0o700, parents=True)
    runtime_token = "runtime-secret-token-value"
    application_token = "application-secret-token-value"
    (home / "service.json").write_text(
        json.dumps(
            {
                "pid": 1234,
                "runtime_id": "runtime-id",
                "url": "http://127.0.0.1:1234",
                "token": runtime_token,
            }
        ),
        encoding="utf-8",
    )
    (home / "endpoint.json").write_text(
        json.dumps({"host": "127.0.0.1", "port": 1234}),
        encoding="utf-8",
    )
    (home / "service.lock").write_text("1234", encoding="ascii")
    (home / "service.log").write_text(
        f"runtime={runtime_token} application={application_token}",
        encoding="utf-8",
    )
    (home / "startup-error.json").write_text(
        json.dumps({"error": f"startup failed with {runtime_token}"}),
        encoding="utf-8",
    )
    proxy_log = tmp_path / "proxy.log"
    proxy_log.write_text(f"Bearer {application_token}", encoding="utf-8")

    diagnostics = _failure_diagnostics(
        app_name=app_name,
        proxy_logs=(proxy_log,),
        secrets=[application_token],
    )

    assert runtime_token not in diagnostics
    assert application_token not in diagnostics
    assert "[REDACTED]" in diagnostics
    assert '"pid": 1234' in diagnostics


def _fixture_client(workspace: Path, app_name: str) -> ApplicationRuntimeClient:
    """Bind the test process to the identity discovered by the spawned fixture."""

    client = ApplicationRuntimeClient(
        app_name=app_name,
        workspace=workspace,
    )
    info_path = client.home / "service.json"
    if not info_path.exists():
        return client
    service_info = json.loads(info_path.read_text(encoding="utf-8"))
    client.runtime_identity = dict(service_info["runtime_identity"])
    client.runtime_fingerprint = str(service_info["runtime_fingerprint"])
    client.artifact_identity = str(service_info["artifact_identity"])
    return client


def _stdio_proxy_processes(app_name: str) -> dict[tuple[int, float], psutil.Process]:
    processes: dict[tuple[int, float], psutil.Process] = {}
    for process in psutil.Process().children(recursive=True):
        try:
            command = " ".join(process.cmdline())
            started_at = process.create_time()
        except (psutil.AccessDenied, psutil.NoSuchProcess, psutil.ZombieProcess):
            continue
        if "stackemic-fastmcp" in command and app_name in command:
            processes[(process.pid, started_at)] = process
    return processes


def _root_proxy_processes(
    processes: dict[tuple[int, float], psutil.Process],
) -> dict[tuple[int, float], psutil.Process]:
    matching_pids = {process.pid for process in processes.values()}
    roots: dict[tuple[int, float], psutil.Process] = {}
    for identity, process in processes.items():
        try:
            parent_pid = process.ppid()
        except (psutil.AccessDenied, psutil.NoSuchProcess, psutil.ZombieProcess):
            continue
        if parent_pid not in matching_pids:
            roots[identity] = process
    return roots


def _owned_proxy_processes(
    app_name: str,
    baseline: set[tuple[int, float]],
) -> dict[tuple[int, float], psutil.Process]:
    return {
        identity: process
        for identity, process in _stdio_proxy_processes(app_name).items()
        if identity not in baseline
    }


def _assert_processes_exited(
    processes: dict[tuple[int, float], psutil.Process],
) -> None:
    _, alive = psutil.wait_procs(list(processes.values()), timeout=10.0)
    survivors: list[tuple[int, float]] = []
    for process in alive:
        expected_identity = next(
            (identity for identity in processes if identity[0] == process.pid),
            (process.pid, -1.0),
        )
        try:
            identity = (process.pid, process.create_time())
        except psutil.AccessDenied:
            survivors.append(expected_identity)
            continue
        except (psutil.NoSuchProcess, psutil.ZombieProcess):
            continue
        if identity in processes:
            survivors.append(identity)
    if survivors:
        raise AssertionError(f"FastMCP proxy processes did not exit: {survivors}")


def _failure_diagnostics(
    *,
    app_name: str,
    proxy_logs: tuple[Path, ...],
    secrets: list[str],
) -> str:
    home = runtime_home(app_name)
    evidence: dict[str, object] = {"application": app_name}
    info_path = home / "service.json"
    try:
        service_info = json.loads(info_path.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        service_info = None
    if isinstance(service_info, dict):
        token = service_info.get("token")
        if isinstance(token, str):
            secrets.append(token)
        evidence["runtime"] = {key: service_info.get(key) for key in ("pid", "runtime_id", "url")}
    endpoint_path = home / "endpoint.json"
    try:
        evidence["endpoint"] = json.loads(endpoint_path.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        evidence["endpoint"] = None
    lock_path = home / "service.lock"
    try:
        evidence["lock_owner_pid"] = lock_path.read_text(encoding="ascii").strip()
    except (FileNotFoundError, OSError, UnicodeDecodeError):
        evidence["lock_owner_pid"] = None

    logs: dict[str, str] = {}
    for path in (home / "startup-error.json", home / "service.log", *proxy_logs):
        try:
            logs[path.name] = path.read_text(encoding="utf-8", errors="replace")[-16_384:]
        except (FileNotFoundError, OSError):
            continue
    rendered = json.dumps({"evidence": evidence, "logs": logs}, sort_keys=True)
    return redact_credentials(rendered, tuple(secrets))


@pytest.mark.integration
@pytest.mark.asyncio
async def test_installed_subprocess_sqlite_write_session_state_and_result_completion(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, env, app_name = _install_fixture_distribution(
        tmp_path,
        accept_runtime_principal=True,
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    workspace = tmp_path / "session-state-workspace"
    first_root = tmp_path / "workspace-42"
    next_root = tmp_path / "workspace-43"
    for path in (workspace, first_root, next_root):
        path.mkdir()
    for key, value in env.items():
        if key.startswith("STACKEMIC_") or key == "PYTHONPATH":
            monkeypatch.setenv(key, value)

    baseline = set(_stdio_proxy_processes(app_name))
    transport = StdioTransport(
        command="stackemic-fastmcp",
        args=["--app", app_name, "--server", "default"],
        env=env,
        cwd=str(workspace),
        keep_alive=True,
    )
    next_transport = StdioTransport(
        command="stackemic-fastmcp",
        args=["--app", app_name, "--server", "default"],
        env=env,
        cwd=str(workspace),
        keep_alive=True,
    )
    owned_processes: dict[tuple[int, float], psutil.Process] = {}
    runtime: ApplicationRuntimeClient | None = None
    try:
        async with Client(
            next_transport,
            timeout=45,
            roots=[Root(uri=first_root.as_uri())],
        ) as client:
            owned_processes.update(_owned_proxy_processes(app_name, baseline))
            sync_result = await asyncio.wait_for(
                client.call_tool(
                    "workspace_sync",
                    {},
                ),
                timeout=20,
            )
            workspaces_result = await asyncio.wait_for(
                client.call_tool("workspace_workspaces", {}),
                timeout=15,
            )
            delete_result = await asyncio.wait_for(
                client.call_tool("workspace_session_state", {"delete": True}),
                timeout=15,
            )

        async with Client(
            transport,
            timeout=45,
            roots=[Root(uri=next_root.as_uri())],
        ) as isolated_client:
            owned_processes.update(_owned_proxy_processes(app_name, baseline))
            next_session_result = await asyncio.wait_for(
                isolated_client.call_tool("workspace_session_state", {}),
                timeout=15,
            )
            next_sync_result = await asyncio.wait_for(
                isolated_client.call_tool(
                    "workspace_sync",
                    {},
                ),
                timeout=15,
            )

        sync_payload = decode_toon(sync_result.content[0].text)
        workspaces_payload = decode_toon(workspaces_result.content[0].text)
        delete_payload = decode_toon(delete_result.content[0].text)
        next_session_payload = decode_toon(next_session_result.content[0].text)
        next_sync_payload = decode_toon(next_sync_result.content[0].text)
        assert sync_payload == {
            "session_id": sync_payload["session_id"],
            "state_workspace_id": "workspace-42",
            "status": "ready",
            "workspace_id": "workspace-42",
            "workspace_path": str(first_root.resolve()),
        }
        assert workspaces_payload == [{"status": "ready", "workspace_id": "workspace-42"}]
        assert delete_payload == {
            "after": None,
            "before": "workspace-42",
            "session_id": sync_payload["session_id"],
        }
        assert next_session_payload == {
            "after": None,
            "before": None,
            "session_id": next_session_payload["session_id"],
        }
        assert next_session_payload["session_id"] != sync_payload["session_id"]
        assert next_sync_payload == {
            "session_id": next_session_payload["session_id"],
            "state_workspace_id": "workspace-43",
            "status": "ready",
            "workspace_id": "workspace-43",
            "workspace_path": str(next_root.resolve()),
        }
        runtime = _fixture_client(workspace, app_name)
    except BaseException:
        print(
            _failure_diagnostics(app_name=app_name, proxy_logs=(), secrets=[]),
            file=sys.stderr,
        )
        raise
    finally:
        owned_processes.update(_owned_proxy_processes(app_name, baseline))
        try:
            try:
                await transport.close()
            finally:
                await next_transport.close()
        finally:
            try:
                await asyncio.to_thread(_assert_processes_exited, owned_processes)
            finally:
                cleanup_client = runtime or _fixture_client(workspace, app_name)
                await asyncio.to_thread(_cleanup_runtime, cleanup_client)


@pytest.mark.integration
@pytest.mark.asyncio
async def test_real_installed_stdio_private_bridge_requires_separate_app_credential(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    count_file, env, app_name = _install_fixture_distribution(tmp_path)
    monkeypatch.syspath_prepend(str(tmp_path))
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    for key, value in env.items():
        if key.startswith("STACKEMIC_") or key == "PYTHONPATH":
            monkeypatch.setenv(key, value)

    with pytest.raises(Exception):
        await _call_protected_tool(app_name=app_name, env=env, workspace=workspace)

    context_file = tmp_path / "application-context.json"
    context_file.write_text(
        json.dumps(
            {
                "headers": {"Authorization": "Bearer application-token"},
                "request_id": "installed-mcp-request",
            }
        ),
        encoding="utf-8",
    )
    context_file.chmod(0o600)
    authenticated_env = {
        **env,
        "STACKEMIC_APPLICATION_CONTEXT_FILE": str(context_file),
    }
    accepted = await _call_protected_tool(
        app_name=app_name,
        env=authenticated_env,
        workspace=workspace,
    )
    client = _fixture_client(workspace, app_name)
    try:
        assert accepted.is_error is False
        payload = decode_toon(accepted.content[0].text)
        assert payload["principal"] == "application"
        assert payload["transport"] == "installed-stdio"
        ready = client.ready()
        service_info = json.loads((client.home / "service.json").read_text(encoding="utf-8"))
        assert ready["mcp"]["runtime_servers"] == ["default"]
        assert ready["mcp"]["public_endpoints"] == {
            "default": {
                "streamable-http": f"{service_info['url']}/mcp/default",
            }
        }
        assert "application-token" not in json.dumps(ready)
        ordinary_transport = StreamableHttpTransport(
            f"{service_info['url']}/mcp/default",
            headers={
                "X-Stackemic-Runtime-Token": service_info["token"],
            },
        )
        # The server requires access, so a runtime token alone cannot connect.
        with pytest.raises(Exception):
            async with Client(ordinary_transport, timeout=45):
                pass
        refused = httpx.post(
            f"{service_info['url']}/mcp/default",
            headers={"X-Stackemic-Runtime-Token": service_info["token"]},
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        )
        assert refused.status_code == 401
        assert refused.headers["www-authenticate"] == "Bearer"
        assert count_file.read_text(encoding="utf-8").splitlines() == [str(ready["pid"])]
    finally:
        _cleanup_runtime(client)


class _ToolListChanges(MessageHandler):
    def __init__(self) -> None:
        self.count = 0

    async def on_tool_list_changed(self, notification: object) -> None:
        self.count += 1


@pytest.mark.integration
@pytest.mark.asyncio
async def test_live_installed_proxy_follows_same_version_content_change(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A stdio proxy that outlives an editable-install change keeps serving tools."""

    count_file, env, app_name = _install_fixture_distribution(tmp_path)
    monkeypatch.syspath_prepend(str(tmp_path))
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    for key, value in env.items():
        if key.startswith("STACKEMIC_") or key == "PYTHONPATH":
            monkeypatch.setenv(key, value)
    context_file = tmp_path / "application-context.json"
    context_file.write_text(
        json.dumps({"headers": {"Authorization": "Bearer application-token"}}),
        encoding="utf-8",
    )
    context_file.chmod(0o600)
    transport = StdioTransport(
        command="stackemic-fastmcp",
        args=["--app", app_name, "--server", "default"],
        env={**env, "STACKEMIC_APPLICATION_CONTEXT_FILE": str(context_file)},
        cwd=str(workspace),
        keep_alive=True,
        log_file=tmp_path / "proxy.log",
    )
    changes = _ToolListChanges()
    current: ApplicationRuntimeClient | None = None
    try:
        async with Client(transport, timeout=45, message_handler=changes) as client:
            before = await client.call_tool_mcp("status_service_info", {})
            assert before.is_error is False, before.content
            [module] = (tmp_path / "_stackemic_applications").glob("*/app.py")
            module.write_text(
                module.read_text(encoding="utf-8")
                + "\nRELEASE_CONTENT = 'same-version-new-bytes'\n",
                encoding="utf-8",
            )
            current = ApplicationRuntimeClient(app_name=app_name, workspace=workspace)
            current_ready = await asyncio.to_thread(current.ensure_running)

            after = await client.call_tool_mcp("status_service_info", {})
            assert after.is_error is False, after.content
            assert changes.count == 1

        ready_now = await asyncio.to_thread(current.probe_readiness)
        assert ready_now["runtime_id"] == current_ready["runtime_id"]
        factory_pids = count_file.read_text(encoding="utf-8").splitlines()
        assert len(factory_pids) == 2
        assert factory_pids[-1] == str(current_ready["pid"])
        # The relay resolves again in a new process that captures the current identity, so no
        # runtime client outlives the change and none reports itself stale.
        log = client_log_file(current.home)
        assert not log.exists() or "application_runtime_stale_client" not in log.read_text(
            encoding="utf-8"
        )
    finally:
        _cleanup_runtime(current or _fixture_client(workspace, app_name))


@pytest.mark.integration
@pytest.mark.asyncio
async def test_an_open_session_shows_that_the_app_is_disabled_and_recovers_after_enable(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    count_file, env, app_name = _install_fixture_distribution(tmp_path)
    monkeypatch.syspath_prepend(str(tmp_path))
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    for key, value in env.items():
        if key.startswith("STACKEMIC_") or key == "PYTHONPATH":
            monkeypatch.setenv(key, value)
    context_file = tmp_path / "application-context.json"
    context_file.write_text(
        json.dumps({"headers": {"Authorization": "Bearer application-token"}}),
        encoding="utf-8",
    )
    context_file.chmod(0o600)
    transport = StdioTransport(
        command="stackemic-fastmcp",
        args=["--app", app_name, "--server", "default"],
        env={**env, "STACKEMIC_APPLICATION_CONTEXT_FILE": str(context_file)},
        cwd=str(workspace),
        keep_alive=True,
        log_file=tmp_path / "proxy.log",
    )
    try:
        async with Client(transport, timeout=45) as client:
            before = await client.call_tool_mcp("status_service_info", {})
            assert before.is_error is False, before.content
            await asyncio.to_thread(
                disable_application_runtime,
                app_name,
                timeout_seconds=30.0,
                reason="memory bug while indexing",
            )

            for _call in range(2):
                try:
                    refused = await client.call_tool_mcp("status_service_info", {})
                except Exception as exc:
                    shown = str(exc)
                else:
                    assert refused.is_error is True
                    shown = str(refused.content)
                assert "application_runtime_disabled" in shown
                assert "memory bug while indexing" in shown
                assert f"stackemic runtime enable {app_name}" in shown
            assert len(count_file.read_text(encoding="utf-8").splitlines()) == 1

            enable_application_runtime(app_name)

            after = await client.call_tool_mcp("status_service_info", {})
            assert after.is_error is False, after.content
            assert len(count_file.read_text(encoding="utf-8").splitlines()) == 2
    finally:
        enable_application_runtime(app_name)
        _cleanup_runtime(_fixture_client(workspace, app_name))


@pytest.mark.integration
@pytest.mark.asyncio
async def test_invalid_application_credential_is_redacted_across_all_mcp_surfaces(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, env, app_name = _install_fixture_distribution(tmp_path)
    monkeypatch.syspath_prepend(str(tmp_path))
    workspace = tmp_path / "invalid-credential-workspace"
    workspace.mkdir()
    for key, value in env.items():
        if key.startswith("STACKEMIC_") or key == "PYTHONPATH":
            monkeypatch.setenv(key, value)

    context_file = tmp_path / "invalid-application-context.json"
    secret = "invalid-application-secret"
    context_file.write_text(
        json.dumps(
            {
                "headers": {"Authorization": f"Bearer {secret}"},
                "request_id": "invalid-installed-request",
            }
        ),
        encoding="utf-8",
    )
    context_file.chmod(0o600)
    denied = await _call_denied_surfaces(
        app_name=app_name,
        env={
            **env,
            "STACKEMIC_APPLICATION_CONTEXT_FILE": str(context_file),
        },
        workspace=workspace,
    )
    client = _fixture_client(workspace, app_name)
    try:
        rendered = "\n".join(denied)
        assert secret not in rendered
        assert "Bearer" not in rendered
        assert "application authentication required" in rendered
        log_text = (client.home / "service.log").read_text(
            encoding="utf-8",
            errors="replace",
        )
        assert secret not in log_text
        assert f"Bearer {secret}" not in log_text
    finally:
        _cleanup_runtime(client)


@pytest.mark.integration
@pytest.mark.asyncio
async def test_live_installed_proxies_reconnect_without_identity_or_credential_leaks(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capfd: pytest.CaptureFixture[str],
) -> None:
    count_file, env, app_name = _install_fixture_distribution(tmp_path)
    monkeypatch.syspath_prepend(str(tmp_path))
    workspace_a = tmp_path / "workspace-a"
    workspace_b = tmp_path / "workspace-b"
    root_a = tmp_path / "root-a"
    root_b = tmp_path / "root-b"
    for path in (workspace_a, workspace_b, root_a, root_b):
        path.mkdir()
    for key, value in env.items():
        if key.startswith("STACKEMIC_") or key == "PYTHONPATH":
            monkeypatch.setenv(key, value)

    def authenticated_env(
        *,
        name: str,
        token: str,
        request_id: str,
    ) -> dict[str, str]:
        context_file = tmp_path / f"{name}-context.json"
        context_file.write_text(
            json.dumps(
                {
                    "headers": {"Authorization": f"Bearer {token}"},
                    "request_id": request_id,
                }
            ),
            encoding="utf-8",
        )
        context_file.chmod(0o600)
        return {
            **env,
            "STACKEMIC_APPLICATION_CONTEXT_FILE": str(context_file),
        }

    proxy_log_a = tmp_path / "proxy-a.log"
    proxy_log_b = tmp_path / "proxy-b.log"
    transport_a = StdioTransport(
        command="stackemic-fastmcp",
        args=[
            "--app",
            app_name,
            "--server",
            "default",
        ],
        env=authenticated_env(
            name="a",
            token="application-a-token",
            request_id="installed-request-a",
        ),
        cwd=str(workspace_a),
        keep_alive=True,
        log_file=proxy_log_a,
    )
    transport_b = StdioTransport(
        command="stackemic-fastmcp",
        args=[
            "--app",
            app_name,
            "--server",
            "default",
        ],
        env=authenticated_env(
            name="b",
            token="application-b-token",
            request_id="installed-request-b",
        ),
        cwd=str(workspace_b),
        keep_alive=True,
        log_file=proxy_log_b,
    )
    baseline_proxy_processes = set(_stdio_proxy_processes(app_name))
    live_proxy_processes: dict[tuple[int, float], psutil.Process] = {}
    runtime: ApplicationRuntimeClient | None = None
    redacted_secrets = ["application-a-token", "application-b-token"]
    service_log = ""
    proxy_logs = ""
    try:
        async with (
            Client(
                transport_a,
                timeout=45,
                roots=[Root(uri=root_a.as_uri())],
                client_info=Implementation(name="installed-client-a", version="1"),
            ) as client_a,
            Client(
                transport_b,
                timeout=45,
                roots=[Root(uri=root_b.as_uri())],
                client_info=Implementation(name="installed-client-b", version="1"),
            ) as client_b,
        ):
            live_proxy_processes.update(_owned_proxy_processes(app_name, baseline_proxy_processes))
            before_a, before_b = await asyncio.gather(
                _read_protected_surfaces(client_a),
                _read_protected_surfaces(client_b),
            )
            runtime = _fixture_client(workspace_a, app_name)
            before_ready = await asyncio.to_thread(runtime.ready)
            before_info = json.loads((runtime.home / "service.json").read_text(encoding="utf-8"))
            redacted_secrets.append(str(before_info["token"]))
            assert len(_root_proxy_processes(live_proxy_processes)) == 2

            stopped = await asyncio.to_thread(
                stop_application_runtime,
                app_name,
                timeout_seconds=10.0,
                client=runtime,
            )
            assert stopped["status"] == "stopped"

            after_a, after_b = await asyncio.gather(
                _read_protected_surfaces(client_a),
                _read_protected_surfaces(client_b),
            )
            after_ready = await asyncio.to_thread(runtime.ready)
            after_info = json.loads((runtime.home / "service.json").read_text(encoding="utf-8"))
            redacted_secrets.append(str(after_info["token"]))

            assert set(_owned_proxy_processes(app_name, baseline_proxy_processes)) == set(
                live_proxy_processes
            )
            assert all(process.is_running() for process in live_proxy_processes.values())
            assert before_ready["runtime_id"] == before_info["runtime_id"]
            assert after_ready["runtime_id"] == after_info["runtime_id"]
            assert before_ready["runtime_id"] != after_ready["runtime_id"]
            assert before_ready["pid"] != after_ready["pid"]
            assert before_info["token"] != after_info["token"]
            assert before_info["url"] == after_info["url"]

            async with httpx.AsyncClient(
                follow_redirects=False,
                trust_env=False,
            ) as private_client:
                stale = await private_client.post(
                    f"{after_info['url']}/_stackemic/runtime/mcp/default",
                    headers={
                        "X-Stackemic-Runtime-Token": before_info["token"],
                    },
                )
            assert stale.status_code == 401

            expectations = (
                (
                    before_a,
                    after_a,
                    "application-a",
                    "installed-request-a",
                    root_a,
                    "installed-client-a",
                ),
                (
                    before_b,
                    after_b,
                    "application-b",
                    "installed-request-b",
                    root_b,
                    "installed-client-b",
                ),
            )
            for before, after, principal, request_id, root, client_id in expectations:
                for phase_name, phase in (("before", before), ("after", after)):
                    for surface in ("tool", "resource", "prompt"):
                        payload = phase[surface]
                        assert payload["principal"] == principal
                        assert payload["request_id"] == request_id
                        assert payload["runtime_request_id"] is None
                        assert payload["roots"] == [{"uri": root.as_uri()}]
                        assert payload["workspace_path"] == str(root.resolve())
                        assert payload["mcp_transport"] == "streamable-http"
                        assert payload["client_id"] == client_id, phase_name
                        assert payload["runtime_token_visible"] is False
                        assert payload["inherited_application_context"] == []

                assert {
                    before[surface]["client_id"] for surface in ("tool", "resource", "prompt")
                } == {client_id}
                assert {
                    after[surface]["client_id"] for surface in ("tool", "resource", "prompt")
                } == {client_id}

            rendered_payloads = json.dumps(
                {
                    "before_a": before_a,
                    "before_b": before_b,
                    "after_a": after_a,
                    "after_b": after_b,
                },
                sort_keys=True,
            )
            for secret in redacted_secrets:
                assert secret not in rendered_payloads

            assert len(count_file.read_text(encoding="utf-8").splitlines()) == 2
    except BaseException as exc:
        exc.add_note(
            "Redacted installed proxy diagnostics: "
            + _failure_diagnostics(
                app_name=app_name,
                proxy_logs=(proxy_log_a, proxy_log_b),
                secrets=redacted_secrets,
            )
        )
        raise
    finally:
        live_proxy_processes.update(_owned_proxy_processes(app_name, baseline_proxy_processes))
        try:
            try:
                await transport_a.close()
            finally:
                await transport_b.close()
        finally:
            try:
                await asyncio.to_thread(_assert_processes_exited, live_proxy_processes)
            finally:
                cleanup_client = runtime or _fixture_client(workspace_a, app_name)
                service_log_path = cleanup_client.home / "service.log"
                if service_log_path.exists():
                    service_log = service_log_path.read_text(encoding="utf-8", errors="replace")
                proxy_logs = "\n".join(
                    path.read_text(encoding="utf-8", errors="replace")
                    for path in (proxy_log_a, proxy_log_b)
                    if path.exists()
                )
                await asyncio.to_thread(_cleanup_runtime, cleanup_client)

    captured = capfd.readouterr()
    rendered_output = "\n".join((captured.out, captured.err, service_log, proxy_logs))
    for secret in redacted_secrets:
        assert secret not in rendered_output


@pytest.mark.integration
@pytest.mark.asyncio
async def test_application_may_explicitly_accept_runtime_capability(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    count_file, env, app_name = _install_fixture_distribution(
        tmp_path,
        accept_runtime_principal=True,
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    workspace = tmp_path / "runtime-principal-workspace"
    workspace.mkdir()
    for key, value in env.items():
        if key.startswith("STACKEMIC_") or key == "PYTHONPATH":
            monkeypatch.setenv(key, value)

    first = await _call_protected_tool(app_name=app_name, env=env, workspace=workspace)
    second = await _call_protected_tool(app_name=app_name, env=env, workspace=workspace)
    client = _fixture_client(workspace, app_name)
    try:
        assert first.is_error is False
        assert second.is_error is False
        first_payload = decode_toon(first.content[0].text)
        second_payload = decode_toon(second.content[0].text)
        for payload in (first_payload, second_payload):
            assert payload["principal"] == f"runtime:{app_name}"
            assert payload["request_id"] == payload["runtime_request_id"]
            assert payload["request_id"] not in {"1", "2", "3", "4"}
        assert first_payload["request_id"] != second_payload["request_id"]
        assert len(count_file.read_text(encoding="utf-8").splitlines()) == 1
    finally:
        _cleanup_runtime(client)


@pytest.mark.asyncio
@pytest.mark.skipif(os.name == "nt", reason="saved targets need Unix inode data")
async def test_a_later_installed_session_joins_the_runtime_without_a_resolver(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _count_file, env, app_name = _install_fixture_distribution(
        tmp_path,
        accept_runtime_principal=True,
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    workspace = tmp_path / "saved-target-workspace"
    workspace.mkdir()
    for key, value in env.items():
        if key.startswith("STACKEMIC_") or key == "PYTHONPATH":
            monkeypatch.setenv(key, value)

    client = _fixture_client(workspace, app_name)
    try:
        # The first start of the runtime writes files into the installation folder. The
        # second session saves the target of the settled installation.
        for _session in range(2):
            await _call_protected_tool(app_name=app_name, env=env, workspace=workspace)

        # A relay that needs the resolver fails with this module name.
        result = await _call_protected_tool(
            app_name=app_name,
            env=env,
            workspace=workspace,
            relay_args=("--resolver-module", "no_such_resolver"),
        )

        assert result.is_error is False
        assert decode_toon(result.content[0].text)["principal"] == f"runtime:{app_name}"
    finally:
        _cleanup_runtime(client)
