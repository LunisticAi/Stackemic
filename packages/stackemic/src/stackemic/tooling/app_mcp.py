"""The MCP entries of one application: targets, names, plan, apply, and removal.

``stackemic mcp``, ``stackemic setup``, ``update``, ``uninstall``, and ``tool uninstall`` call this
module, so they all register a server in the same way and print the same texts. The
application is read in its own environment: the uv tool environment of an installed app, or
``uv run`` in a source checkout.
"""

from __future__ import annotations

import json
import re
import subprocess
import tomllib
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from stackemic.adapters.sdk.mcp_names import mcp_server_key_problem
from stackemic.packaging.entry_points import APPLICATIONS_ENTRY_POINT_GROUP

from . import agents
from .agents import Server
from .project import find_project
from .toolbox import management, mcp_credentials

_EXPIRY_WARNING = timedelta(days=30)
_LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
_ENTRY_POINT_TABLE = f'[project.entry-points."{APPLICATIONS_ENTRY_POINT_GROUP}"]'
_NO_CHANGE = frozenset({"keep"})

RELOAD_HINT = "Restart or reload the agent, then ask it to list its MCP tools."
NOTHING_TO_CHANGE = "Nothing to change."


@dataclass(frozen=True)
class Target:
    app: str
    project: Path | None  # the checkout; None for an installed app


class InputError(ValueError):
    """The command cannot use what it was given. Exit code 2."""


class TargetError(InputError):
    """The command names no application. Exit code 2."""


class AppError(RuntimeError):
    """The application or an agent stopped the plan. Exit code 1."""


@dataclass(frozen=True)
class AppServer:
    server: str
    auth: str
    command: str
    args: tuple[str, ...]
    env: Mapping[str, str]
    http_path: str | None
    credential_ready: bool
    credential_expires: datetime | None
    credential_days: int | None

    @property
    def needs_credential(self) -> bool:
        return self.auth == "application-context"


@dataclass(frozen=True)
class AppState:
    """The answer of the operation ``entries``."""

    development: bool
    environment_file: Path | None
    login_service: bool
    running: bool
    servers: tuple[AppServer, ...]


@dataclass(frozen=True)
class AppPlan:
    target: Target
    development: bool
    agents: agents.AgentPlan
    credentials: tuple[str, ...]  # the servers that get a new credential
    kept: tuple[str, ...]  # the servers that keep their credential
    environment_file: Path | None  # a new or changed file; None: no change
    forget_environment: bool
    notes: tuple[str, ...]  # shown in the plan
    warnings: tuple[str, ...]  # shown in the plan, on stderr
    after: tuple[str, ...]  # shown after a successful run
    servers: tuple[AppServer, ...] = ()
    user: str | None = None
    environment: Path | None = None  # the file that the app reads after the apply
    entries: tuple[Server, ...] = ()
    hosts: tuple[str, ...] = ()  # the agents that get the entries
    left_out: tuple[str, ...] = ()  # the agents whose entries stay as they are

    @property
    def owner(self) -> str:
        return _owner(self.target)


# Texts


def setup_command(target: Target) -> str:
    """``stackemic mcp setup`` for this target: an app name always means the installed app."""
    name = "" if target.project is not None else f" {target.app}"
    return f"stackemic mcp setup{name}"


def _runtime_command(target: Target, rest: str) -> str:
    """A runtime command acts on the environment that is called, so a checkout needs uv."""
    runner = "uv run " if target.project is not None else ""
    return f"{runner}stackemic runtime {rest}"


def _entry_name(target: Target, server: str) -> str:
    suffix = "-dev" if target.project is not None else ""
    return f"{target.app}-{server}{suffix}"


def _owner(target: Target) -> str:
    return agents.owner_for(target.app, development=target.project is not None)


def _variable(app: str, server: str) -> str:
    return re.sub(r"[^A-Za-z0-9]", "_", f"{app}_{server}_AUTHORIZATION").upper()


def token_variable_text(app: str, server: str) -> str:
    return (
        f'Set {_variable(app, server)} to "Bearer <token>" in the environment that starts your '
        "agents."
    )


def expiry_warning(target: Target, server: str, expires: datetime) -> str:
    return (
        f"The credential of {_entry_name(target, server)} expires on {expires.date()}. Replace "
        f"it: {setup_command(target)} --renew"
    )


def first_credential_text(app: str) -> str:
    return (
        f"The agents can do everything that this user can do in {app}. Use --user to choose a "
        "user with fewer rights."
    )


def environment_text(path: Path, names: Sequence[str]) -> str:
    plural = "variable" if len(names) == 1 else "variables"
    listed = f" ({', '.join(names)})" if names else ""
    return f"Environment: {path.name}, {len(names)} {plural}{listed}"


def git_warning(path: Path) -> str:
    return f"Git tracks {path}. Remove it: git rm --cached {path.name}"


def restart_text(target: Target) -> str:
    return (
        f"{target.app} still runs with its old variables. Restart it: "
        f"{_runtime_command(target, f'stop {target.app}')}. The next call of an agent starts "
        "it again."
    )


def environment_hint(target: Target) -> str:
    return (
        f"If {target.app} needs variables such as an API key: "
        f"{setup_command(target)} --environment-file PATH"
    )


def login_service_text(target: Target, path: Path | None) -> str:
    command = _runtime_command(
        target, f"service install {target.app} --environment-file {path or 'PATH'}"
    )
    return f"The login service of {target.app} has its own environment. Run: {command}"


def left_out_warning(label: str) -> str:
    return f"{label} is left out: {agents.TOKEN_AS_TEXT}."


def plain_http_warning(url: str) -> str:
    return f"{url} sends the token without encryption. Use https."


def removed_credential_text(expires: datetime | None) -> str:
    lasts = "stays valid" if expires is None else f"works until {expires.date()}"
    return (
        f"The credential file is deleted. A copy of the token {lasts}. To stop it now, change "
        "the password of the user or deactivate the account."
    )


def credential_rows(plan: AppPlan) -> list[tuple[str, str, str]]:
    """One row for each credential of the plan: server, action, detail."""
    now = datetime.now(UTC)
    rows = []
    for server in plan.servers:
        expires = server.credential_expires
        if server.server in plan.credentials:
            if expires is not None and expires <= now:
                detail = f"the old one expired on {expires.date()}"
            else:
                detail = f"acts as {plan.user or 'the only active user'}"
                if server.credential_days is not None:
                    detail += f", valid for {server.credential_days} days"
            rows.append((server.server, "create", detail))
        elif server.server in plan.kept:
            detail = "(replace it with --renew)"
            if expires is not None:
                detail = f"expires {expires.date()} {detail}"
            rows.append((server.server, "keep", detail))
    return rows


def changes(plan: AppPlan) -> bool:
    """Whether an apply of ``plan`` changes anything."""
    return bool(
        plan.credentials
        or plan.environment_file
        or plan.forget_environment
        or any(change.action not in _NO_CHANGE for change in plan.agents.changes)
    )


def record(plan: AppPlan, result: agents.AgentResult | None) -> dict[str, Any]:
    """One item of ``apps`` in the output of ``--json``."""
    return {
        "app": plan.target.app,
        "development": plan.development,
        "environment_file": None if plan.environment is None else str(plan.environment),
        "credentials": [
            {"server": server, "action": action} for server, action, _ in credential_rows(plan)
        ],
        "agents": _agents_record(plan.agents, result),
    }


def removal_record(
    target: Target, plan: agents.AgentPlan, result: agents.AgentResult | None
) -> dict[str, Any]:
    """One removed item of ``apps`` in the output of ``--json``."""
    return {
        "app": target.app,
        "development": target.project is not None,
        "agents": _agents_record(plan, result),
    }


def _agents_record(plan: agents.AgentPlan, result: agents.AgentResult | None) -> dict[str, Any]:
    return {
        "plan": [asdict(row) for row in plan.changes],
        "results": [] if result is None else [asdict(row) for row in result.changes],
        "error": None if result is None else result.error,
        "next_steps": [] if result is None else list(result.next_steps),
    }


# Targets and the application


def resolve_targets(app: str | None, cwd: Path) -> tuple[Target, ...]:
    """The installed app ``app``, or each application of the project in ``cwd``."""
    if app is not None:
        installed = management.installed_applications("mcp")
        if app not in installed:
            raise TargetError(
                f"Unknown installed app '{app}'. {_installed_text(installed)} Install one: "
                "stackemic tool mcp install ."
            )
        return (Target(app, None),)
    project = find_project(cwd)
    if project is None:
        raise TargetError(
            "No Stackemic project in this folder. "
            f"{_installed_text(management.installed_applications('mcp'))} Run: stackemic mcp "
            "setup APP"
        )
    data = tomllib.loads((project / "pyproject.toml").read_text(encoding="utf-8"))
    table = data.get("project", {}).get("entry-points", {})
    names = tuple(table.get(APPLICATIONS_ENTRY_POINT_GROUP, {}))
    if not names:
        raise TargetError(f"{project / 'pyproject.toml'} has no entry in {_ENTRY_POINT_TABLE}.")
    return tuple(Target(name, project) for name in names)


def _installed_text(installed: Sequence[str]) -> str:
    listed = ", ".join(installed) if installed else "none"
    return f"Installed apps with MCP servers: {listed}."


def run_app(target: Target, operation: str, args: list[str]) -> subprocess.CompletedProcess[str]:
    """One toolbox operation of the MCP adapter in the environment of the application."""
    if target.project is None:
        return management.run_installed_output(target.app, "mcp", operation, args)
    from .toolbox.bootstrap import run_project_output

    return run_project_output(target.project, ("mcp", operation, target.app, *args))


def _call(target: Target, operation: str, args: Sequence[str]) -> Any:
    result = run_app(target, operation, list(args))
    if result.returncode == 0:
        return json.loads(result.stdout or "{}")
    lines = [line for line in result.stderr.strip().splitlines() if line.strip()]
    message = lines[-1].removeprefix("Toolbox error: ") if lines else f"{operation} failed."
    if result.returncode == 2:
        fix = "uv sync" if target.project is not None else f"stackemic tool upgrade {target.app}"
        message = f"The environment of {target.app} is too old ({message}). Run: {fix}"
    raise AppError(message)


def _profile_args(profile: str | None) -> list[str]:
    return [] if profile is None else ["--profile", profile]


def read_state(
    target: Target,
    *,
    profile: str | None,
    environment_file: Path | None,
    ignore_environment: bool = False,
) -> AppState:
    args = _profile_args(profile)
    if ignore_environment:
        args.append("--ignore-environment")
    if environment_file is not None:
        args += ["--environment-file", str(environment_file)]
    found = _call(target, "entries", args)
    servers = tuple(
        AppServer(
            server=item["server"],
            auth=item["auth"],
            command=item["command"],
            args=tuple(item["args"]),
            env=dict(item["env"]),
            http_path=item["http_path"],
            credential_ready=item["credential_ready"],
            credential_expires=(
                None
                if item["credential_expires"] is None
                else datetime.fromisoformat(item["credential_expires"])
            ),
            credential_days=item["credential_days"],
        )
        for item in found["servers"]
    )
    stored = found["environment_file"]
    return AppState(
        development=found["development"],
        environment_file=None if stored is None else Path(stored),
        login_service=found["login_service"],
        running=found["running"],
        servers=servers,
    )


def entries(target: Target, state: AppState, *, url: str | None) -> list[agents.Server]:
    """The agent entry of each server: local stdio, or HTTP below ``url``."""
    found = []
    for server in state.servers:
        name = _entry_name(target, server.server)
        if url is None:
            found.append(agents.Server(name, server.command, server.args, server.env))
            continue
        if server.http_path is None:
            raise InputError(f"The server '{server.server}' has no HTTP transport.")
        headers: dict[str, str | Mapping[str, str]] = {}
        if server.auth != "public":
            headers["Authorization"] = {"env": _variable(target.app, server.server)}
        found.append(agents.Server(name, url=url.rstrip("/") + server.http_path, headers=headers))
    return found


# Plan, apply, and removal


def _check_url(url: str) -> None:
    parts = urlsplit(url)
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        raise InputError("--url must start with http:// or https:// and name a host.")


def check_url_options(url: str | None, *, local_options: bool) -> None:
    """Refuse a wrong ``--url``, or ``--url`` with an option of a local server."""
    if url is None:
        return
    if local_options:
        raise InputError(
            "--url names a remote server: it has its own users and variables. Remove "
            "--user, --renew, --profile, and the environment file option."
        )
    _check_url(url)


def _environment_names(path: Path) -> tuple[str, ...]:
    """The variable names of a checked environment file."""
    from stackemic.runtime.application_service.supervision import (
        SupervisorError,
        read_environment_file,
    )

    try:
        return tuple(read_environment_file(path))
    except SupervisorError as exc:
        message = str(exc)
        raise InputError(message if str(path) in message else f"{path}: {message}") from exc


def _tracked_by_git(path: Path) -> bool:
    try:
        result = subprocess.run(
            ["git", "-C", str(path.parent), "ls-files", "--error-unmatch", "--", path.name],
            capture_output=True,
            check=False,
        )
    except OSError:
        return False
    return result.returncode == 0


def _agent_plan(
    owner: str, servers: Sequence[agents.Server], chosen: Sequence[str], left_out: Sequence[str]
) -> agents.AgentPlan:
    """Exactly ``servers`` on ``chosen``; the owner's entries on other agents are removed."""
    owned = agents.owned_hosts(owner)
    hosts = [host for host in chosen if host not in left_out]
    span = [
        host
        for host in agents.HOST_IDS
        if host not in left_out and (host in hosts or host in owned)
    ]
    if not span:
        return agents.no_plan(owner)
    if not hosts:
        return agents.plan_removal(owner)
    wanted = [replace(server, hosts=tuple(hosts)) for server in servers]
    return agents.plan_servers(owner, wanted, span)


def build_plan(
    target: Target,
    hosts: Sequence[str],
    *,
    explicit: bool,
    user: str | None,
    renew: bool,
    url: str | None,
    profile: str | None,
    environment_file: Path | None,
    forget_environment: bool,
) -> AppPlan:
    """What a setup of ``target`` on ``hosts`` does. Writes nothing and starts nothing."""
    names: tuple[str, ...] = ()
    local = user or renew or profile or environment_file or forget_environment
    check_url_options(url, local_options=bool(local))
    if environment_file is not None:
        environment_file = environment_file.expanduser().absolute()
        names = _environment_names(environment_file)
    state = read_state(
        target,
        profile=profile,
        environment_file=environment_file,
        ignore_environment=forget_environment,
    )
    if state.login_service and (environment_file is not None or forget_environment):
        raise InputError(login_service_text(target, environment_file))
    owner = _owner(target)
    first_setup = not agents.owned_hosts(owner)
    servers = entries(target, state, url=url)

    notes: list[str] = []
    warnings: list[str] = []
    after: list[str] = []
    agent_plan = _agent_plan(owner, servers, hosts, ())
    left_out = sorted(
        {
            host
            for change in agent_plan.problems
            if change.reason == agents.TOKEN_AS_TEXT
            for host in change.hosts
        },
        key=agents.HOST_IDS.index,
    )
    if left_out:
        labels = {agent.id: agent.label for agent in agents.detect_agents()}
        if explicit:
            listed = ", ".join(labels[host] for host in left_out)
            raise AppError(
                f"{listed}: {agents.TOKEN_AS_TEXT}. Remove {', '.join(left_out)} from --agents."
            )
        warnings += [left_out_warning(labels[host]) for host in left_out]
        agent_plan = _agent_plan(owner, servers, hosts, left_out)

    credentials: tuple[str, ...] = ()
    kept: tuple[str, ...] = ()
    if url is None and hosts:
        needing = [server for server in state.servers if server.needs_credential]
        create = [s for s in needing if renew or user or not s.credential_ready]
        credentials = tuple(s.server for s in create)
        kept = tuple(s.server for s in needing if s not in create)
        soon = datetime.now(UTC) + _EXPIRY_WARNING
        warnings += [
            expiry_warning(target, s.server, s.credential_expires)
            for s in needing
            if s.server in kept and s.credential_expires and s.credential_expires < soon
        ]
        if credentials and not any(s.credential_ready for s in needing):
            notes.append(first_credential_text(target.app))
    elif url is not None:
        if urlsplit(url).scheme == "http" and urlsplit(url).hostname not in _LOCAL_HOSTS:
            if any(server.headers for server in servers):
                warnings.append(plain_http_warning(url))
        for found in state.servers:
            if found.auth != "public":
                text = token_variable_text(target.app, found.server)
                notes.append(text)
                after.append(text)

    for server in servers:
        if problem := mcp_server_key_problem(server.name):
            notes.append(problem)

    new_file = None
    if environment_file is not None:
        notes.append(environment_text(environment_file, names))
        if _tracked_by_git(environment_file):
            warnings.append(git_warning(environment_file))
        if environment_file != state.environment_file:
            new_file = environment_file
    forget = forget_environment and state.environment_file is not None
    # The content of a stored file can change under the same path.
    if state.running and (environment_file is not None or forget):
        after.append(restart_text(target))
    if (
        url is None
        and first_setup
        and hosts
        and environment_file is None
        and state.environment_file is None
        and not state.login_service
    ):
        after.append(environment_hint(target))

    return AppPlan(
        target=target,
        development=state.development,
        agents=agent_plan,
        credentials=credentials,
        kept=kept,
        environment_file=new_file,
        forget_environment=forget,
        notes=tuple(notes),
        warnings=tuple(warnings),
        after=tuple(after),
        servers=state.servers,
        user=user,
        environment=None if forget else environment_file or state.environment_file,
        entries=tuple(servers),
        hosts=tuple(host for host in hosts if host not in left_out),
        left_out=tuple(left_out),
    )


def apply_plan(
    plan: AppPlan, *, user: str | None, profile: str | None, retry: str
) -> agents.AgentResult:
    """Write the environment path, then each credential, then the agent entries. A conflict
    stops before any write; a failed credential changes no agent."""
    # A write of another plan in the same run changes the files, so the agent part is planned
    # again here.
    current = _agent_plan(plan.owner, plan.entries, plan.hosts, plan.left_out)
    if any(change.action == "conflict" for change in current.changes):
        return agents.apply(current, retry)
    try:
        if plan.environment_file is not None:
            args = ["--file", str(plan.environment_file)]
            _call(plan.target, "environment", [*args, *_profile_args(profile)])
        elif plan.forget_environment:
            _call(plan.target, "environment", ["--remove", *_profile_args(profile)])
        for server in plan.credentials:
            args = [server, *(["--user", user] if user else []), *_profile_args(profile)]
            _call(plan.target, "credential", args)
    except AppError as exc:
        return agents.AgentResult(agents.not_written(current.changes), (), error=str(exc))
    return agents.apply(current, retry)


def plan_removal(target: Target) -> agents.AgentPlan:
    """The removal of every entry of ``target`` from every agent. Writes nothing."""
    return agents.plan_removal(_owner(target))


def removal_notes(target: Target) -> tuple[str, ...]:
    """What the user must know after the removal. Read before it deletes the files."""
    files = sorted((mcp_credentials.credential_root() / _owner(target)).rglob("*.json"))
    if not files:
        return ()
    expiries = [found for found in map(mcp_credentials.expires_at, files) if found]
    return (removed_credential_text(max(expiries, default=None)),)


def apply_removal(target: Target) -> agents.AgentResult:
    """Remove the entries, then the credentials and the stored environment path."""
    result = agents.apply(plan_removal(target))
    if not result.ok:
        return result
    mcp_credentials.remove_credentials(_owner(target))
    if target.project is None:
        # The environment of an uninstalled app is gone, so this process forgets the path.
        from stackemic.runtime.application_service import paths
        from stackemic.runtime.application_service.environment_file import (
            forget_environment_file,
        )

        forget_environment_file(paths.profile_runtime_home(target.app, None))
        return result
    try:
        _call(target, "environment", ["--remove"])
    except AppError as exc:
        return replace(result, error=str(exc))
    return result


__all__ = [
    "NOTHING_TO_CHANGE",
    "RELOAD_HINT",
    "AppError",
    "AppPlan",
    "AppServer",
    "AppState",
    "InputError",
    "Target",
    "TargetError",
    "apply_plan",
    "apply_removal",
    "build_plan",
    "changes",
    "check_url_options",
    "credential_rows",
    "entries",
    "plan_removal",
    "read_state",
    "record",
    "removal_notes",
    "resolve_targets",
    "run_app",
    "setup_command",
]
