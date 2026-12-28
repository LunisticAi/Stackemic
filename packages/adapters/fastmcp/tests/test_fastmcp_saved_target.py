"""A relay connects to a running runtime from its saved target, without a Python process."""

from __future__ import annotations

import json
import os
import shutil
import stat
import sys
from collections.abc import Callable
from pathlib import Path

import pytest
from stackemic.adapters.fastmcp import saved_target
from stackemic.adapters.fastmcp.saved_target import (
    ObservedInstallation,
    observe_installation,
    save_target,
)
from stackemic.runtime.application_service import MCPRuntimeTarget
from stackemic.runtime.application_service.installation_state import path_state
from stackemic.transport.headers import CaseInsensitiveHeaders

from packages.adapters.fastmcp.tests._relay_harness import (
    RUNTIME_A,
    RUNTIME_B,
    Recorded,
    RelayHarness,
    Reply,
    Runtime,
    handshake,
    initialize_result,
    json_reply,
    resolution,
    serve,
    standard,
)
from packages.adapters.fastmcp.tests.test_fastmcp_relay import (
    close_relay_pipes,  # noqa: F401
)

pytestmark = pytest.mark.skipif(os.name == "nt", reason="saved targets need Unix inode data")

_TOKEN = "saved-runtime-token"
_READY = {
    "status": "ready",
    "runtime_id": RUNTIME_A,
    "schema_attestation": {"configured": True, "verified": True},
}


def _responding(ready: dict[str, object] | None = None) -> Callable[[Recorded], Reply]:
    def respond(request: Recorded) -> Reply:
        if request.path == "/_stackemic/runtime/ready":
            return json_reply(_READY if ready is None else ready, session=None)
        return standard(request)

    return respond


class _Installation:
    """One installed app with its runtime home, and the relays that a client starts for it."""

    def __init__(self, folder: Path, runtime: Runtime) -> None:
        self.folder = folder
        self.runtime = runtime
        self.home = folder / "runtime-home"
        self.home.mkdir()
        self.module = folder / "app.py"
        self.module.write_text("VERSION = 1\n", encoding="utf-8")
        self.write_service(RUNTIME_A)

    @property
    def base_url(self) -> str:
        return self.runtime.target().url.split("/_stackemic", 1)[0]

    def write_service(self, runtime_id: str) -> None:
        service = self.home / "service.json"
        service.write_text(
            json.dumps({"runtime_id": runtime_id, "url": self.base_url, "token": _TOKEN}),
            encoding="utf-8",
        )
        service.chmod(0o600)

    def start(self, env: dict[str, str] | None = None) -> RelayHarness:
        return RelayHarness(self.folder, [resolution(self.runtime.target())], env=env)

    def resolver_runs(self, env: dict[str, str] | None = None) -> int:
        """Run one session and return how many Python resolvers it started."""

        harness = self.start(env)
        assert handshake(harness) == initialize_result(0)
        assert harness.close() == 0
        return len(harness.resolver_calls())

    def save(
        self,
        *,
        auth_contract: str = "runtime-capability",
        context_file: Path | None = None,
        env: dict[str, str] | None = None,
    ) -> Path:
        harness = self.start(env)
        handshake(harness)
        harness.close()
        argv = harness.resolver_calls()[0]["argv"]
        path = Path(argv[argv.index("--save-target") + 1])
        watched = [self.module, *([context_file] if context_file is not None else [])]
        assert save_target(
            path,
            server="users",
            target=MCPRuntimeTarget(
                name="users",
                url=self.runtime.target().url,
                auth_contract=auth_contract,
                runtime_id=RUNTIME_A,
                artifact_identity="artifact-a",
                request_timeout_seconds=5.0,
                headers=CaseInsensitiveHeaders(
                    {
                        "x-stackemic-runtime-token": _TOKEN,
                        "x-stackemic-artifact-identity": "artifact-a",
                    }
                ),
            ),
            runtime_home=self.home,
            installation=ObservedInstallation(
                states={str(item): path_state(item) for item in watched},
                context_file=str(context_file) if context_file is not None else None,
            ),
        )
        return path


def test_a_later_session_starts_no_resolver_and_sends_the_same_headers(tmp_path: Path) -> None:
    with serve(_responding()) as runtime:
        installation = _Installation(tmp_path, runtime)
        installation.save()
        runtime.requests.clear()

        assert installation.resolver_runs() == 0

    ready, *session = runtime.requests
    assert ready.headers["authorization"] == f"Bearer {_TOKEN}"
    for request in session:
        assert request.path == "/_stackemic/runtime/mcp/users"
        assert request.headers["x-stackemic-runtime-token"] == _TOKEN
        assert request.headers["x-stackemic-artifact-identity"] == "artifact-a"
        assert request.headers["x-stackemic-default-workspace-path"] == str(Path.cwd().resolve())
        assert "authorization" not in request.headers


def test_a_changed_installation_or_runtime_runs_the_resolver(tmp_path: Path) -> None:
    with serve(_responding()) as runtime:
        installation = _Installation(tmp_path, runtime)
        installation.save()
        installation.module.write_text("VERSION = 22\n", encoding="utf-8")
        assert installation.resolver_runs() == 1

        installation.save()
        assert installation.resolver_runs() == 0
        installation.write_service(RUNTIME_B)
        assert installation.resolver_runs() == 1


@pytest.mark.parametrize(
    "ready",
    [
        {**_READY, "runtime_id": RUNTIME_B},
        {**_READY, "status": "stopping"},
        {**_READY, "schema_attestation": {"configured": True, "verified": False}},
    ],
)
def test_a_runtime_that_does_not_confirm_the_target_runs_the_resolver(
    tmp_path: Path, ready: dict[str, object]
) -> None:
    with serve(_responding(ready)) as runtime:
        installation = _Installation(tmp_path, runtime)
        installation.save()

        assert installation.resolver_runs() == 1


def test_a_stopped_runtime_runs_the_resolver(tmp_path: Path) -> None:
    with serve(standard) as restarted:
        with serve(_responding()) as stopped:
            installation = _Installation(tmp_path, stopped)
            installation.save()
        installation.runtime = restarted

        assert installation.resolver_runs() == 1


def test_a_damaged_saved_target_runs_the_resolver(tmp_path: Path) -> None:
    with serve(_responding()) as runtime:
        installation = _Installation(tmp_path, runtime)
        path = installation.save()
        for damaged in ("", "[]", '{"version": 1}', '{"version": 99}'):
            path.write_text(damaged, encoding="utf-8")
            assert installation.resolver_runs() == 1


def test_application_credentials_come_from_the_context_file_only(tmp_path: Path) -> None:
    context = tmp_path / "context.json"
    context.write_text(
        json.dumps({"headers": {"Authorization": "Bearer app-secret"}, "request_id": "r1"}),
        encoding="utf-8",
    )
    context.chmod(0o600)
    env = {"STACKEMIC_APPLICATION_CONTEXT_FILE": str(context)}
    with serve(_responding()) as runtime:
        installation = _Installation(tmp_path, runtime)
        path = installation.save(auth_contract="application-context", context_file=context, env=env)
        saved = path.read_text(encoding="utf-8")
        assert "app-secret" not in saved
        assert _TOKEN not in saved
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        runtime.requests.clear()

        assert installation.resolver_runs(env) == 0
        assert runtime.requests[1].headers["authorization"] == "Bearer app-secret"
        assert runtime.requests[1].headers["x-request-id"] == "r1"

        context.chmod(0o644)
        assert installation.resolver_runs(env) == 1


def test_no_target_is_saved_for_a_context_that_belongs_to_one_process(tmp_path: Path) -> None:
    assert observe_installation("shop", environ={"STACKEMIC_APPLICATION_CONTEXT_FD": "3"}) is None
    relative = {"STACKEMIC_APPLICATION_CONTEXT_FILE": "context.json"}
    assert observe_installation("shop", environ=relative) is None

    with serve(standard) as runtime:
        harness = RelayHarness(
            tmp_path,
            [resolution(runtime.target())],
            env={"STACKEMIC_APPLICATION_CONTEXT_FD": "3"},
        )
        handshake(harness)
        harness.close()
    assert "--save-target" not in harness.resolver_calls()[0]["argv"]


def test_no_target_is_saved_when_the_runtime_changed_during_the_resolution(tmp_path: Path) -> None:
    with serve(_responding()) as runtime:
        installation = _Installation(tmp_path, runtime)
        path = installation.save()
        before = path.read_bytes()
        installation.write_service(RUNTIME_B)
        with pytest.raises(AssertionError):
            installation.save()
        assert path.read_bytes() == before


def test_saving_removes_targets_that_no_resolution_wrote_for_a_long_time(tmp_path: Path) -> None:
    folder = tmp_path / "mcp-targets"
    folder.mkdir()
    old, recent = folder / "old.json", folder / "recent.json"
    for item in (old, recent):
        item.write_text("{}", encoding="utf-8")
    os.utime(old, (0, 0))

    saved_target._write_private(folder / "new.json", {})

    assert sorted(item.name for item in folder.iterdir()) == ["new.json", "recent.json"]


def _environment(folder: Path) -> Path:
    """Create a versioned environment folder with an interpreter and an MCP command."""

    (folder / "bin").mkdir(parents=True)
    (folder / "bin" / "python").symlink_to(os.path.realpath(sys.executable))
    (folder / "bin" / "users-mcp").write_text("", encoding="utf-8")
    return folder / "bin" / "python"


def test_a_running_relay_uses_the_environment_that_replaced_its_own(tmp_path: Path) -> None:
    python = _environment(tmp_path / "v1")
    command = tmp_path / "users-mcp"
    command.symlink_to(tmp_path / "v1" / "bin" / "users-mcp")
    with serve(standard) as restarted:
        with serve(standard) as stopped:
            harness = RelayHarness(
                tmp_path,
                [
                    resolution(stopped.target()),
                    resolution(restarted.target(runtime_id=RUNTIME_B)),
                ],
                python=python,
                launcher=command,
            )
            handshake(harness)
            harness.send({"jsonrpc": "2.0", "id": 1, "method": "ping"})
            assert harness.receive()["id"] == 1
        shutil.rmtree(tmp_path / "v1")
        harness.send({"jsonrpc": "2.0", "id": 2, "method": "ping"})
        failure = harness.receive()["error"]["message"]
        assert str(python) in failure
        assert "Restart the MCP client." in failure

        _environment(tmp_path / "v2")
        command.unlink()
        command.symlink_to(tmp_path / "v2" / "bin" / "users-mcp")
        harness.send({"jsonrpc": "2.0", "id": 3, "method": "ping"})

        assert harness.receive() == {"jsonrpc": "2.0", "id": 3, "result": {"echo": "ping"}}
        harness.close()


def test_the_folder_of_the_client_does_not_shadow_the_resolver(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = tmp_path / "project"
    project.mkdir()
    (project / "json.py").write_text("raise SystemExit('shadowed')\n", encoding="utf-8")
    monkeypatch.chdir(project)
    with serve(standard) as runtime:
        harness = RelayHarness(tmp_path, [resolution(runtime.target())])

        assert handshake(harness) == initialize_result(0)
        harness.close()
