"""The shared logic that registers the MCP servers of one application in the coding agents."""

from __future__ import annotations

import json
import subprocess
import tomllib
from datetime import UTC, datetime, timedelta
from pathlib import Path
from subprocess import CompletedProcess
from types import SimpleNamespace
from typing import Any

import pytest
from stackemic.runtime.application_service import environment_file, paths
from stackemic.tooling import agents, app_mcp
from stackemic.tooling.app_mcp import Target
from stackemic.tooling.toolbox import management, mcp_credentials

from tools.test_runtime_isolation import use_account_runtime_root

SHOP = Target("shop", None)


def _server(name: str, auth: str = "application-context", **values: Any) -> dict[str, Any]:
    needs = auth == "application-context"
    return {
        "server": name,
        "auth": auth,
        "command": "/tools/bin/shop-mcp",
        "args": ["--app", "shop", "--server", name],
        "env": {"STACKEMIC_APPLICATION_CONTEXT_FILE": f"/private/{name}.json"} if needs else {},
        "http_path": f"/mcp/{name}",
        "credential_file": f"/private/{name}.json" if needs else None,
        "credential_ready": not needs,
        "credential_expires": None,
        "credential_days": 365 if needs else None,
        **values,
    }


@pytest.fixture
def app(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> SimpleNamespace:
    """One installed app behind a fake app environment, and Codex and Cursor in a sandbox."""
    home = tmp_path / "home"
    for folder in (".codex", ".cursor", ".config/Code/User"):
        (home / folder).mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    for name, folder in (
        ("XDG_CONFIG_HOME", ".config"),
        ("XDG_DATA_HOME", ".local/share"),
        ("XDG_STATE_HOME", ".local/state"),
        ("XDG_CACHE_HOME", ".cache"),
    ):
        monkeypatch.setenv(name, str(home / folder))
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    monkeypatch.setenv("PATH", f"{bin_dir}:/usr/bin:/bin")
    monkeypatch.setattr(
        "setmyvibe.integrations.processes.Processes.running", lambda self, name: False
    )
    use_account_runtime_root(monkeypatch, tmp_path / "account")
    monkeypatch.setattr(mcp_credentials, "credential_root", lambda: tmp_path / "credentials")
    monkeypatch.setattr(environment_file, "environment_root", lambda: tmp_path / "environments")

    state: dict[str, Any] = {
        "app": "shop",
        "development": False,
        "environment_file": None,
        "login_service": False,
        "running": False,
        "servers": [_server("support")],
    }
    calls: list[tuple[str, list[str]]] = []
    failures: dict[str, CompletedProcess[str]] = {}

    def run_app(target: Target, operation: str, args: list[str]) -> CompletedProcess[str]:
        calls.append((operation, list(args)))
        if operation in failures:
            return failures[operation]
        payload: dict[str, Any] = {}
        if operation == "entries":
            payload = state
        return CompletedProcess([], 0, json.dumps(payload), "")

    monkeypatch.setattr(app_mcp, "run_app", run_app)

    def codex(name: str) -> dict[str, Any] | None:
        path = home / ".codex" / "config.toml"
        servers = tomllib.loads(path.read_text()).get("mcp_servers", {}) if path.exists() else {}
        return servers.get(name)

    return SimpleNamespace(
        state=state, calls=calls, failures=failures, codex=codex, home=home, root=tmp_path
    )


def _plan(target: Target = SHOP, hosts: tuple[str, ...] = ("codex",), **options: Any):
    values: dict[str, Any] = {
        "explicit": False,
        "user": None,
        "renew": False,
        "url": None,
        "profile": None,
        "environment_file": None,
        "forget_environment": False,
    }
    values.update(options)
    return app_mcp.build_plan(target, hosts, **values)


def _apply(plan, **options: Any):
    values: dict[str, Any] = {"user": None, "profile": None, "retry": "stackemic mcp setup shop"}
    values.update(options)
    return app_mcp.apply_plan(plan, **values)


def _env_file(folder: Path, content: str = "SHOP_API_KEY=FAKE-SECRET\n", mode: int = 0o600):
    path = folder / "shop.env"
    path.write_text(content, encoding="utf-8")
    path.chmod(mode)
    return path


def _project(folder: Path, apps: tuple[str, ...]) -> Path:
    folder.mkdir(exist_ok=True)
    points = "".join(f'{name} = "{name}:app"\n' for name in apps)
    table = f'[project.entry-points."stackemic.apps"]\n{points}' if apps else ""
    (folder / "pyproject.toml").write_text(
        f'[project]\nname = "x"\nversion = "1"\ndependencies = ["stackemic"]\n{table}'
    )
    return folder


# Targets


def test_the_target_of_a_project_is_its_checkout(tmp_path: Path) -> None:
    project = _project(tmp_path / "p", ("shop",))

    assert app_mcp.resolve_targets(None, project) == (Target("shop", project),)


def test_a_project_with_two_apps_gives_two_targets(tmp_path: Path) -> None:
    project = _project(tmp_path / "p", ("shop", "admin"))

    targets = app_mcp.resolve_targets(None, project)

    assert [target.app for target in targets] == ["shop", "admin"]


def test_the_target_of_a_name_is_the_installed_app(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(management, "installed_applications", lambda interface=None: ("shop",))

    assert app_mcp.resolve_targets("shop", tmp_path) == (SHOP,)


def test_an_unknown_app_names_the_installed_ones(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(management, "installed_applications", lambda interface=None: ("shop",))

    with pytest.raises(app_mcp.TargetError) as refused:
        app_mcp.resolve_targets("blog", tmp_path)

    assert "shop" in str(refused.value)
    assert "stackemic tool mcp install ." in str(refused.value)


def test_no_target_names_the_installed_apps_and_the_command(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(management, "installed_applications", lambda interface=None: ("shop",))

    with pytest.raises(app_mcp.TargetError) as refused:
        app_mcp.resolve_targets(None, tmp_path)

    assert "shop" in str(refused.value) and "stackemic mcp setup APP" in str(refused.value)


def test_a_project_without_an_entry_point_is_refused(tmp_path: Path) -> None:
    project = _project(tmp_path / "p", ())

    with pytest.raises(app_mcp.TargetError, match=r'entry-points."stackemic.apps"'):
        app_mcp.resolve_targets(None, project)


# Entries


def test_stdio_entries_are_registered_after_the_credential(app: SimpleNamespace) -> None:
    plan = _plan()
    assert plan.credentials == ("support",) and plan.kept == ()
    assert app.codex("shop-support") is None

    result = _apply(plan)

    assert result.ok, result.error
    assert app.codex("shop-support")["command"] == "/tools/bin/shop-mcp"
    assert [operation for operation, _ in app.calls] == ["entries", "credential"]


def test_the_entries_of_a_checkout_end_with_dev(app: SimpleNamespace) -> None:
    app.state["development"] = True

    plan = _plan(Target("shop", app.root))
    assert _apply(plan).ok

    assert app.codex("shop-support-dev") is not None
    assert agents.owned_hosts("stackemic-checkout-shop") == ("codex",)


@pytest.mark.parametrize(("auth", "header"), [("application-context", True), ("public", False)])
def test_http_entries_have_a_header_only_with_an_identity(
    app: SimpleNamespace, auth: str, header: bool
) -> None:
    app.state["servers"] = [_server("support", auth)]

    plan = _plan(url="https://shop.example.com/")
    assert plan.credentials == ()
    assert _apply(plan).ok

    entry = app.codex("shop-support")
    assert entry["url"] == "https://shop.example.com/mcp/support"
    variable = "SHOP_SUPPORT_AUTHORIZATION"
    assert entry.get("env_http_headers") == ({"Authorization": variable} if header else None)
    message = f'Set {variable} to "Bearer <token>" in the environment that starts your agents.'
    assert (message in plan.notes, message in plan.after) == (header, header)


def test_a_server_without_http_is_refused_with_url(app: SimpleNamespace) -> None:
    app.state["servers"] = [_server("support", http_path=None)]

    with pytest.raises(app_mcp.InputError, match="support"):
        _plan(url="https://shop.example.com")


@pytest.mark.parametrize("url", ["shop.example.com", "ftp://shop.example.com", "https://"])
def test_a_wrong_url_is_refused(app: SimpleNamespace, url: str) -> None:
    with pytest.raises(app_mcp.InputError, match="http"):
        _plan(url=url)


@pytest.mark.parametrize(
    "option",
    [
        {"user": "ada"},
        {"renew": True},
        {"profile": "live"},
        {"environment_file": Path("shop.env")},
        {"forget_environment": True},
    ],
)
def test_url_refuses_the_options_of_a_local_server(
    app: SimpleNamespace, option: dict[str, Any]
) -> None:
    with pytest.raises(app_mcp.InputError, match="its own users and variables"):
        _plan(url="https://shop.example.com", **option)


def test_renew_replaces_a_ready_credential_and_keeps_it_otherwise(
    app: SimpleNamespace,
) -> None:
    app.state["servers"] = [_server("support", credential_ready=True)]

    assert (_plan().credentials, _plan().kept) == ((), ("support",))
    assert _plan(renew=True).credentials == ("support",)
    assert _plan(user="ada").credentials == ("support",)


@pytest.mark.parametrize("forget", [True, False])
def test_only_a_plan_that_forgets_the_file_ignores_it(app: SimpleNamespace, forget: bool) -> None:
    _plan(forget_environment=forget)

    assert ("--ignore-environment" in app.calls[0][1]) is forget


def test_a_failed_credential_leaves_each_agent_unchanged(app: SimpleNamespace) -> None:
    app.failures["credential"] = CompletedProcess(
        [], 1, "", "noise\nToolbox error: The application has no active user.\n"
    )

    result = _apply(_plan())

    assert result.error == "The application has no active user."
    assert {change.action for change in result.changes} == {"failed"}
    assert app.codex("shop-support") is None


def test_an_app_environment_without_entries_names_the_fix(app: SimpleNamespace) -> None:
    app.failures["entries"] = CompletedProcess([], 2, "", "invalid choice: 'entries'\n")

    with pytest.raises(app_mcp.AppError, match="stackemic tool upgrade shop"):
        _plan()
    with pytest.raises(app_mcp.AppError, match="uv sync"):
        _plan(Target("shop", app.root))


def test_a_server_that_the_app_no_longer_has_leaves_the_agents(app: SimpleNamespace) -> None:
    app.state["servers"] = [_server("support"), _server("catalog", "public")]
    assert _apply(_plan()).ok
    app.state["servers"] = [_server("support", credential_ready=True)]

    assert _apply(_plan()).ok

    assert app.codex("shop-catalog") is None and app.codex("shop-support") is not None


def test_an_agent_that_is_cleared_loses_its_entries(app: SimpleNamespace) -> None:
    assert _apply(_plan(hosts=("codex", "cursor"))).ok

    assert _apply(_plan(hosts=("cursor",))).ok

    assert agents.owned_hosts("stackemic-app-shop") == ("cursor",)


def test_removal_takes_the_entries_and_the_credentials(app: SimpleNamespace) -> None:
    assert _apply(_plan()).ok
    credential = mcp_credentials.credential_file("stackemic-app-shop", "shop", "support")
    mcp_credentials.write_credential(credential, {"authorization": "Bearer x"})
    home = paths.profile_runtime_home("shop", None)
    environment_file.store_environment_file(home, _env_file(app.root))

    notes = app_mcp.removal_notes(SHOP)
    result = app_mcp.apply_removal(SHOP)

    assert result.ok, result.error
    assert app.codex("shop-support") is None and not credential.exists()
    assert environment_file.stored_environment_file(home) is None
    assert notes == (
        "The credential file is deleted. A copy of the token stays valid. To stop it now, "
        "change the password of the user or deactivate the account.",
    )
    assert (app.root / "shop.env").exists()


# Messages


def _rows(plan) -> list[tuple[str, str, str]]:
    return app_mcp.credential_rows(plan)


def test_message_credential_will_be_created(app: SimpleNamespace) -> None:
    assert _rows(_plan()) == [
        ("support", "create", "acts as the only active user, valid for 365 days")
    ]
    assert _rows(_plan(user="ada@shop.example"))[0][2] == (
        "acts as ada@shop.example, valid for 365 days"
    )
    app.state["servers"] = [_server("support", credential_days=None)]
    assert _rows(_plan())[0][2] == "acts as the only active user"


def test_message_credential_stays(app: SimpleNamespace) -> None:
    app.state["servers"] = [
        _server("support", credential_ready=True, credential_expires="2099-12-27T00:00:00+00:00")
    ]
    plan = _plan()

    assert _rows(plan) == [("support", "keep", "expires 2099-12-27 (replace it with --renew)")]
    assert plan.warnings == ()


def test_message_credential_has_expired(app: SimpleNamespace) -> None:
    app.state["servers"] = [_server("support", credential_expires="2020-12-27T00:00:00+00:00")]

    assert _rows(_plan()) == [("support", "create", "the old one expired on 2020-12-27")]


def test_message_credential_expires_soon(app: SimpleNamespace) -> None:
    soon = datetime.now(UTC) + timedelta(days=10)
    app.state["servers"] = [
        _server("support", credential_ready=True, credential_expires=soon.isoformat())
    ]

    assert _plan().warnings == (
        f"The credential of shop-support expires on {soon.date()}. Replace it: "
        "stackemic mcp setup shop --renew",
    )


def test_message_first_credential_of_an_app(app: SimpleNamespace) -> None:
    app.state["servers"] = [_server("support"), _server("admin")]
    message = (
        "The agents can do everything that this user can do in shop. Use --user to choose a "
        "user with fewer rights."
    )

    assert _plan().notes.count(message) == 1
    app.state["servers"] = [_server("support", credential_ready=True), _server("admin")]
    assert message not in _plan().notes


def test_message_environment_file(app: SimpleNamespace) -> None:
    path = _env_file(app.root, "SHOP_API_KEY=FAKE-SECRET\nSHOP_REGION=eu\n")
    plan = _plan(environment_file=path)

    assert "Environment: shop.env, 2 variables (SHOP_API_KEY, SHOP_REGION)" in plan.notes
    assert plan.environment_file == path
    assert "FAKE-SECRET" not in repr(plan)
    assert _apply(plan).ok
    assert ("environment", ["--file", str(path)]) in app.calls
    app.state["environment_file"] = str(path)
    assert _plan(environment_file=path).environment_file is None


@pytest.mark.parametrize(
    ("content", "mode", "expected"),
    [
        ("A=1\n", 0o644, "can be read by other users. Run: chmod 600 "),
        ("A=1\nFAKE-SECRET\n", 0o600, "Line 2"),
    ],
)
def test_message_environment_file_is_wrong(
    app: SimpleNamespace, content: str, mode: int, expected: str
) -> None:
    path = _env_file(app.root, content, mode)

    with pytest.raises(app_mcp.InputError) as refused:
        _plan(environment_file=path)

    assert expected in str(refused.value) and str(path) in str(refused.value)
    assert "FAKE-SECRET" not in str(refused.value)
    assert app.calls == []


def test_message_git_tracks_the_environment_file(app: SimpleNamespace) -> None:
    path = _env_file(app.root)
    subprocess.run(["git", "init", "-q", str(app.root)], check=True)
    assert _plan(environment_file=path).warnings == ()
    subprocess.run(["git", "-C", str(app.root), "add", "-f", "shop.env"], check=True)

    assert _plan(environment_file=path).warnings == (
        f"Git tracks {path}. Remove it: git rm --cached shop.env",
    )


def test_message_restart_after_a_new_environment_file(app: SimpleNamespace) -> None:
    app.state["running"] = True
    path = _env_file(app.root)

    plan = _plan(environment_file=path)

    assert (
        "shop still runs with its old variables. Restart it: stackemic runtime stop shop. The "
        "next call of an agent starts it again."
    ) in plan.after
    assert all("still runs" not in text for text in _plan().after)
    checkout = _plan(Target("shop", app.root), environment_file=path)
    assert any("uv run stackemic runtime stop shop" in text for text in checkout.after)


def test_message_first_setup_without_an_environment_file(app: SimpleNamespace) -> None:
    message = (
        "If shop needs variables such as an API key: "
        "stackemic mcp setup shop --environment-file PATH"
    )

    plan = _plan()
    assert message in plan.after
    assert _apply(plan).ok
    assert message not in _plan().after


def test_message_login_service_owns_the_environment(app: SimpleNamespace) -> None:
    app.state["login_service"] = True

    with pytest.raises(app_mcp.InputError) as refused:
        _plan(environment_file=_env_file(app.root))

    assert str(refused.value) == (
        "The login service of shop has its own environment. Run: "
        f"stackemic runtime service install shop --environment-file {app.root / 'shop.env'}"
    )


def test_message_agent_left_out_without_variable_syntax(app: SimpleNamespace) -> None:
    plan = _plan(hosts=("codex", "copilot"), url="https://shop.example.com")

    assert plan.warnings == (
        "GitHub Copilot (VS Code) is left out: it would store the token as text in its configuration.",
    )
    assert [change.hosts for change in plan.agents.changes] == [("codex",)]


def test_an_agent_that_is_left_out_keeps_its_entry(app: SimpleNamespace) -> None:
    local = _apply(_plan(hosts=("codex", "copilot")))
    assert local.ok, local.error
    plan = _plan(hosts=("codex", "copilot"), url="https://shop.example.com", explicit=False)

    result = _apply(plan)

    assert result.ok, result.error
    assert [(row.hosts, row.action) for row in result.changes] == [
        (row.hosts, row.action) for row in plan.agents.changes
    ]
    assert "copilot" in agents.owned_hosts("stackemic-app-shop")


def test_message_agent_without_variable_syntax_in_agents(app: SimpleNamespace) -> None:
    with pytest.raises(app_mcp.AppError) as refused:
        _plan(hosts=("codex", "copilot"), url="https://shop.example.com", explicit=True)

    assert str(refused.value) == (
        "GitHub Copilot (VS Code): it would store the token as text in its configuration. "
        "Remove copilot from --agents."
    )
    assert app.codex("shop-support") is None


@pytest.mark.parametrize(
    ("url", "warned"),
    [
        ("http://shop.example.com", True),
        ("http://127.0.0.1:8000", False),
        ("http://localhost", False),
        ("https://shop.example.com", False),
    ],
)
def test_message_token_without_encryption(app: SimpleNamespace, url: str, warned: bool) -> None:
    message = f"{url} sends the token without encryption. Use https."

    assert (message in _plan(url=url).warnings) is warned


def test_message_remove_with_a_credential_that_expires(app: SimpleNamespace) -> None:
    credential = mcp_credentials.credential_file("stackemic-app-shop", "shop", "support")
    # A JWT whose payload is {"exp": 4102358400}.
    token = "a.eyJleHAiOiA0MTAyMzU4NDAwfQ.c"
    mcp_credentials.write_credential(credential, {"authorization": f"Bearer {token}"})

    assert "A copy of the token works until 2099-12-31." in app_mcp.removal_notes(SHOP)[0]


def test_a_long_entry_name_is_noted(app: SimpleNamespace) -> None:
    app.state["servers"] = [_server("s.v1", "public")]

    assert any("contains a dot" in note for note in _plan().notes)


def test_nothing_to_change(app: SimpleNamespace) -> None:
    app.state["servers"] = [_server("support", credential_ready=True)]
    first = _plan()
    assert app_mcp.changes(first)
    assert _apply(first).ok

    assert not app_mcp.changes(_plan())


def test_plans_of_one_run_apply_one_after_the_other(app: SimpleNamespace) -> None:
    first, second = _plan(), _plan(Target("shop", app.root))

    assert _apply(first).ok
    result = _apply(second)

    assert result.ok, result.error
    assert app.codex("shop-support") and app.codex("shop-support-dev") is not None
