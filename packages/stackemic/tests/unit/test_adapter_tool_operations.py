"""Installed adapter tool operations; no app runtime or client settings are started."""

from __future__ import annotations

import json
import os
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from stackemic.tooling import trust as trust_store
from stackemic.tooling.toolbox import management


def test_cli_commands_and_native_args_use_installed_runtime(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from stackemic.adapters.cli import toolbox

    calls: list[object] = []
    runtime = SimpleNamespace(
        cli_commands=lambda: {"names": ["items list"]},
        invoke_cli=lambda args: pytest.fail("Use native launcher context"),
    )
    context = SimpleNamespace(
        runtime=lambda app, interface: calls.append((app, interface)) or runtime,
        require=lambda app, interface: calls.append((app, interface)),
    )
    monkeypatch.setattr(
        "stackemic.adapters.cli.launcher.main",
        lambda app_name, argv: calls.append((app_name, argv)) or 0,
    )
    assert toolbox.commands("shop", context=context) == 0
    assert '"items list"' in capsys.readouterr().out
    assert toolbox.run("shop", ["items", "list"], context=context) == 0
    assert capsys.readouterr().out == ""
    assert toolbox.help("shop", "items", context=context) == 0
    assert calls[-1] == ("shop", ["items", "--help"])
    assert calls.count(("shop", "cli")) == 3


_CONTEXT_KEY = "STACKEMIC_APPLICATION_CONTEXT_FILE"
_PROFILE_KEY = "STACKEMIC_RUNTIME_PROFILE"


@pytest.fixture
def mcp_tool(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> SimpleNamespace:
    """One installed app with an authenticated, a capability, and a public MCP server."""
    from stackemic.adapters.fastmcp import toolbox
    from stackemic.runtime.application_service import environment_file
    from stackemic.tooling.toolbox import mcp_credentials

    from tools.test_runtime_isolation import use_account_runtime_root

    use_account_runtime_root(monkeypatch, tmp_path)
    monkeypatch.delenv(_PROFILE_KEY, raising=False)
    monkeypatch.setattr(mcp_credentials, "credential_root", lambda: tmp_path / "credentials")
    monkeypatch.setattr(environment_file, "environment_root", lambda: tmp_path / "environments")

    def client(auth: str, path: str) -> SimpleNamespace:
        return SimpleNamespace(
            installed_auth=auth, transports={"streamable-http": SimpleNamespace(path=path)}
        )

    clients = {
        "support": client("application-context", "/mcp/support"),
        "status": client("runtime-capability", "/mcp/status"),
        "catalog": client("public", "/mcp/catalog"),
    }
    owner = SimpleNamespace(
        mcp=SimpleNamespace(names=lambda: tuple(clients), generated_clients=lambda: clients),
        outputs={
            "fastmcp": SimpleNamespace(
                runtime_mounts=tuple(
                    SimpleNamespace(metadata={"server": name}, credential=None) for name in clients
                )
            )
        },
        _auth_runtime=SimpleNamespace(AGENT_CREDENTIAL_LIFETIME=timedelta(days=365)),
        _auth_runtimes={},
    )
    context = SimpleNamespace(
        require=lambda app, interface: owner,
        runtime=lambda app, interface: pytest.fail("Listing must not start a runtime"),
    )
    monkeypatch.setattr(toolbox, "_executable", lambda app: Path("/tools/bin/shop-mcp"))
    return SimpleNamespace(toolbox=toolbox, context=context, home=tmp_path, owner=owner)


def _supervise(monkeypatch: pytest.MonkeyPatch, profile: str) -> None:
    import sys

    from stackemic.runtime.application_service import supervision

    monkeypatch.setenv(_PROFILE_KEY, profile)
    manager = supervision.SupervisorManager.SYSTEMD
    supervision.write_supervisor_registration(
        supervision.SupervisorRegistration(
            app_name="shop",
            manager=manager,
            label=supervision.supervisor_label("shop", manager),
            unit_path=supervision.supervisor_unit_path("shop", manager),
            interpreter=Path(sys.executable).absolute(),
            environment_prefix=Path(sys.prefix).resolve(),
            environment_file=None,
            starts_at=supervision.SupervisorStart.LOGIN,
        )
    )
    monkeypatch.delenv(_PROFILE_KEY)


def _entries(mcp_tool: SimpleNamespace, capsys: pytest.CaptureFixture[str], **options) -> dict:
    assert mcp_tool.toolbox.entries("shop", context=mcp_tool.context, **options) == 0
    return json.loads(capsys.readouterr().out)


def _files(folder: Path) -> list[str]:
    return sorted(str(path.relative_to(folder)) for path in folder.rglob("*") if path.is_file())


def test_entries_describe_every_server_and_write_nothing(
    mcp_tool: SimpleNamespace, capsys: pytest.CaptureFixture[str]
) -> None:
    before = _files(mcp_tool.home)

    state = _entries(mcp_tool, capsys)

    assert {key: state[key] for key in state if key != "servers"} == {
        "app": "shop",
        "development": False,
        "environment_file": None,
        "login_service": False,
        "running": False,
    }
    support, status, catalog = state["servers"]
    credential = support["credential_file"]
    assert credential.endswith("support.json") and "stackemic-app-shop" in credential
    assert support == {
        "server": "support",
        "auth": "application-context",
        "command": "/tools/bin/shop-mcp",
        "args": ["--app", "shop", "--server", "support"],
        "env": {_CONTEXT_KEY: credential},
        "http_path": "/mcp/support",
        "credential_file": credential,
        "credential_ready": False,
        "credential_expires": None,
        "credential_days": 365,
    }
    for server in (status, catalog):
        assert server["env"] == {} and server["credential_file"] is None
        assert server["credential_ready"] is True and server["credential_days"] is None
    assert _files(mcp_tool.home) == before


def test_entries_of_a_checkout_use_the_environment_and_the_development_name(
    mcp_tool: SimpleNamespace,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from stackemic.adapters.fastmcp.launcher import relay_executable
    from stackemic.runtime.application_service import paths

    monkeypatch.setattr(paths, "development_runtime_profile", lambda app: "dev-shop")

    state = _entries(mcp_tool, capsys)

    support = state["servers"][0]
    assert state["development"] is True
    assert support["command"] == str(relay_executable())
    assert "stackemic-checkout-shop" in support["credential_file"]
    with pytest.raises(ValueError, match="own runtime profile"):
        mcp_tool.toolbox.entries("shop", context=mcp_tool.context, profile="live")


def test_entries_can_ignore_a_missing_environment_file(
    mcp_tool: SimpleNamespace, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    from stackemic.tooling.toolbox import runtime_profiles

    path = tmp_path / "shop.env"
    path.write_text("SHOP_API_KEY=FAKE-SECRET\n", encoding="utf-8")
    path.chmod(0o600)
    runtime_profiles.store_environment("shop", path)
    path.unlink()

    state = _entries(mcp_tool, capsys, ignore_environment=True)

    assert state["environment_file"] == str(path)


def test_entries_with_a_supervised_profile_select_it(
    mcp_tool: SimpleNamespace,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    default = _entries(mcp_tool, capsys)["servers"][0]["credential_file"]
    _supervise(monkeypatch, "live")

    state = _entries(mcp_tool, capsys, profile="live")

    support = state["servers"][0]
    assert support["env"] == {_PROFILE_KEY: "live", _CONTEXT_KEY: support["credential_file"]}
    assert support["credential_file"] != default
    assert state["login_service"] is True
    assert _PROFILE_KEY not in os.environ


@pytest.mark.parametrize("profile", ["", "../up", "a/b", "a" * 65, ".hidden"])
def test_invalid_profile_is_refused(mcp_tool: SimpleNamespace, profile: str) -> None:
    from stackemic.runtime.application_service.paths import RuntimeProfileError

    with pytest.raises(RuntimeProfileError):
        mcp_tool.toolbox.entries("shop", context=mcp_tool.context, profile=profile)


def test_profile_without_supervisor_registration_is_refused(mcp_tool: SimpleNamespace) -> None:
    with pytest.raises(LookupError) as refused:
        mcp_tool.toolbox.entries("shop", context=mcp_tool.context, profile="live")

    message = str(refused.value)
    assert "no supervisor registration" in message
    assert "stackemic runtime service install shop --profile live" in message


def test_environment_stores_the_path_and_never_the_values(
    mcp_tool: SimpleNamespace,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SHOP_KEY", "before")
    path = mcp_tool.home / "shop.env"
    path.write_text("SHOP_KEY=FAKE-SECRET\n", encoding="utf-8")
    path.chmod(0o600)
    toolbox, context = mcp_tool.toolbox, mcp_tool.context

    assert toolbox.environment("shop", context=context, file=path) == 0
    assert json.loads(capsys.readouterr().out) == {"environment_file": str(path)}
    state = _entries(mcp_tool, capsys)
    assert state["environment_file"] == str(path) and "FAKE-SECRET" not in json.dumps(state)
    assert os.environ["SHOP_KEY"] == "FAKE-SECRET", "the app loads with the stored variables"
    for written in (mcp_tool.home / "environments").rglob("*.json"):
        assert "FAKE-SECRET" not in written.read_text(encoding="utf-8")

    assert toolbox.environment("shop", context=context, remove=True) == 0
    assert json.loads(capsys.readouterr().out) == {"environment_file": None}


def _issuing(mcp_tool: SimpleNamespace, issue) -> SimpleNamespace:
    runtime = SimpleNamespace(issue_mcp_credential=issue)
    return SimpleNamespace(require=mcp_tool.context.require, runtime=lambda app, interface: runtime)


def test_credential_is_written_privately_and_never_printed(
    mcp_tool: SimpleNamespace, capsys: pytest.CaptureFixture[str]
) -> None:
    asked: list[tuple[str, str | None]] = []

    def issue(server: str, account: str | None) -> dict[str, str]:
        asked.append((server, account))
        return {"authorization": "Bearer FAKE-CREDENTIAL"}

    context = _issuing(mcp_tool, issue)

    assert mcp_tool.toolbox.credential("shop", "support", context=context, user="ada") == 0

    out = capsys.readouterr()
    assert "FAKE-CREDENTIAL" not in out.out + out.err
    path = Path(json.loads(out.out)["credential_file"])
    assert json.loads(path.read_text()) == {"headers": {"authorization": "Bearer FAKE-CREDENTIAL"}}
    assert asked == [("support", "ada")]
    assert _entries(mcp_tool, capsys)["servers"][0]["credential_ready"] is True


@pytest.mark.parametrize("server", ["status", "catalog"])
def test_credential_of_a_public_server_is_refused(mcp_tool: SimpleNamespace, server: str) -> None:
    with pytest.raises(ValueError, match="needs no credential"):
        mcp_tool.toolbox.credential("shop", server, context=mcp_tool.context)


def test_a_missing_issuer_names_both_fixes(mcp_tool: SimpleNamespace) -> None:
    from stackemic.runtime.application_service import ApplicationRuntimeConflict

    def issue(server: str, account: str | None) -> dict[str, str]:
        raise ApplicationRuntimeConflict("No provider can issue a credential.")

    with pytest.raises(ValueError) as refused:
        mcp_tool.toolbox.credential("shop", "support", context=_issuing(mcp_tool, issue))

    assert "credential=" in str(refused.value) and 'access="public"' in str(refused.value)


def test_mcp_listing_and_unknown_servers(
    mcp_tool: SimpleNamespace, capsys: pytest.CaptureFixture[str]
) -> None:
    assert mcp_tool.toolbox.servers("shop", context=mcp_tool.context) == 0
    assert capsys.readouterr().out == "support\nstatus\ncatalog\n"
    with pytest.raises(LookupError, match="absent"):
        mcp_tool.toolbox.credential("shop", "absent", context=mcp_tool.context)


def test_mcp_inspection_keeps_schema_and_prompt_arguments() -> None:
    from stackemic.adapters.fastmcp.toolbox import _catalog

    entry = SimpleNamespace(
        model_dump=lambda **kwargs: {
            "name": "lookup",
            "description": "Find an item",
            "inputSchema": {"type": "object", "properties": {"id": {"type": "string"}}},
            "arguments": [{"name": "id", "required": True}],
        }
    )
    assert _catalog([entry])[0]["inputSchema"]["properties"]["id"]["type"] == "string"
    assert _catalog([entry])[0]["arguments"][0]["required"] is True


def test_http_commands_reject_missing_primary_and_print_projection(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from stackemic.tooling.toolbox import http

    missing = SimpleNamespace(require=lambda app: SimpleNamespace(outputs={}))
    with pytest.raises(LookupError, match="primary"):
        http.routes("shop", context=missing)
    route = SimpleNamespace(
        metadata={"http_method": "GET", "path": "/items"}, name="Item.list", visible=True
    )
    output = SimpleNamespace(
        is_primary=True,
        kind="asgi",
        adapter_name="fastapi",
        projection=SimpleNamespace(routes=(route,)),
    )
    context = SimpleNamespace(require=lambda app: SimpleNamespace(outputs={"fastapi": output}))
    assert http.routes("shop", context=context) == 0
    assert '"/items"' in capsys.readouterr().out
    monkeypatch.setattr(
        http,
        "ApplicationRuntimeClient",
        lambda app_name: SimpleNamespace(ensure_running=lambda: {"status": "ready"}),
    )
    assert http.check("shop", context=context) == 0
    assert "ready" in capsys.readouterr().out
    with pytest.raises(ValueError, match="port"):
        http.serve("shop", context=context, port=65536)


def test_swagger_url_uses_output_mount_and_only_open_uses_browser(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from stackemic.adapters.swagger import toolbox

    output = SimpleNamespace(
        adapter_name="swagger",
        metadata={"mount_path": "/api/reference", "target_base_url": "https://api.example"},
    )
    context = SimpleNamespace(
        require=lambda app: SimpleNamespace(outputs={"api_docs": output}),
        asgi_listeners=lambda app: [{"host": "127.0.0.1", "port": 8030}],
    )
    opened: list[str] = []
    monkeypatch.setattr(toolbox.webbrowser, "open", lambda url: opened.append(url) or True)
    assert toolbox.url("shop", context=context) == 0
    assert capsys.readouterr().out == "/api/reference\n"
    assert opened == []
    assert toolbox.open("shop", context=context) == 0
    assert opened == ["http://127.0.0.1:8030/api/reference"]


def test_plan_refuses_an_untrusted_project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    project = tmp_path / "project"
    project.mkdir()
    (project / "pyproject.toml").write_text('[project]\nname = "demo"\n', encoding="utf-8")
    trust_store.untrust(tmp_path)
    monkeypatch.setattr(
        management,
        "bootstrap_project_command",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("toolbox ran")),
    )

    with pytest.raises(ValueError, match="is not trusted"):
        management.plan(project)


# The application lifecycle and the coding agents ----------------------------------------


def _tool(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *argv: str) -> int:
    from stackemic.runtime.application_service import environment_file
    from stackemic.tooling.cli import main
    from stackemic.tooling.toolbox import mcp_credentials

    from tools.test_runtime_isolation import use_account_runtime_root

    use_account_runtime_root(monkeypatch, tmp_path / "account")
    monkeypatch.setattr(mcp_credentials, "credential_root", lambda: tmp_path / "credentials")
    monkeypatch.setattr(environment_file, "environment_root", lambda: tmp_path / "environments")
    return main(["tool", *argv])


def test_uninstall_removes_the_entries_and_credentials_of_the_app(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from stackemic.tooling import agents
    from stackemic.tooling.toolbox import mcp_credentials

    applied: list[str] = []
    monkeypatch.setattr(management, "uninstall", lambda app: 0)
    monkeypatch.setattr(agents, "plan_removal", lambda owner: agents.no_plan(owner))
    monkeypatch.setattr(
        agents,
        "apply",
        lambda plan, retry="": applied.append(plan.owner) or agents.AgentResult((), ()),
    )
    monkeypatch.setattr(mcp_credentials, "credential_root", lambda: tmp_path / "credentials")
    credential = tmp_path / "credentials" / "stackemic-app-shop" / "home" / "support.json"
    mcp_credentials.write_credential(credential, {"authorization": "Bearer x"})

    assert _tool(monkeypatch, tmp_path, "uninstall", "shop") == 0

    assert applied == ["stackemic-app-shop"] and not credential.exists()
    assert "The credential file is deleted." in capsys.readouterr().out


def test_uninstall_without_setmyvibe_prints_one_note(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from stackemic.tooling import agents

    def missing(owner: str):
        raise agents.AgentsUnavailable("Agent configuration needs setmyvibe.")

    monkeypatch.setattr(management, "uninstall", lambda app: 0)
    monkeypatch.setattr(agents, "plan_removal", missing)

    assert _tool(monkeypatch, tmp_path, "uninstall", "shop") == 0

    captured = capsys.readouterr()
    assert (captured.out + captured.err).count("setmyvibe") == 1


@pytest.mark.parametrize(
    ("verb", "interfaces", "owned", "hinted"),
    [
        ("install", ("mcp",), (), True),
        ("install", ("cli",), (), False),
        ("upgrade", ("mcp",), ("codex",), True),
        ("upgrade", ("mcp",), (), False),
    ],
)
def test_install_and_upgrade_name_the_mcp_setup(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    verb: str,
    interfaces: tuple[str, ...],
    owned: tuple[str, ...],
    hinted: bool,
) -> None:
    from stackemic.tooling import agents

    apps: list[str] = [] if verb == "install" else ["shop"]
    monkeypatch.setattr(
        management,
        "installed_applications",
        lambda interface=None: tuple(a for a in apps if interface in (None, *interfaces)),
    )
    monkeypatch.setattr(management, "install", lambda project, extras=(): apps.append("shop") or 0)
    monkeypatch.setattr(management, "upgrade", lambda app: 0)
    monkeypatch.setattr(agents, "owned_hosts", lambda owner: owned)

    assert _tool(monkeypatch, tmp_path, verb, "shop") == 0

    line = "Give its MCP servers to your agents: stackemic mcp setup shop"
    assert (line in capsys.readouterr().out) is hinted
