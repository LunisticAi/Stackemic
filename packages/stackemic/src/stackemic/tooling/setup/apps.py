"""The MCP servers of the installed apps in ``setup``, ``update``, and ``uninstall``.

Each app goes through :mod:`stackemic.tooling.app_mcp`, so these commands register a server as
``stackemic mcp setup`` does. The ownership record of setmyvibe says which apps are set up.
"""

from __future__ import annotations

import subprocess
from collections.abc import Mapping
from dataclasses import dataclass, replace

from .. import agents, app_mcp
from ..agents import AgentPlan, AgentResult
from ..app_mcp import AppPlan, Target
from ..toolbox import management
from .plan import Mode


@dataclass(frozen=True)
class AppChanges:
    """What one run does with the apps."""

    plans: tuple[AppPlan, ...] = ()
    removals: tuple[tuple[Target, AgentPlan], ...] = ()
    warnings: tuple[str, ...] = ()
    errors: tuple[tuple[str, str], ...] = ()  # app, message: the app could not be planned


@dataclass(frozen=True)
class AppRun:
    """The result of one app."""

    app: str
    result: AgentResult
    plan: AppPlan | None  # None for a removal or an app that could not be planned
    after: tuple[str, ...]


def _names(interface: str | None = None) -> tuple[str, ...]:
    """The installed apps; none when uv, which holds them, does not answer."""
    try:
        return management.installed_applications(interface)
    except (OSError, RuntimeError, subprocess.CalledProcessError):
        return ()


def installed() -> tuple[str, ...]:
    """The installed apps with MCP servers, when this machine can configure agents."""
    return _names("mcp") if agents.available() else ()


def _owner(app: str) -> str:
    return agents.owner_for(app, development=False)


def _owned(app: str) -> tuple[str, ...]:
    return agents.owned_hosts(_owner(app))


def _removal(app: str) -> tuple[Target, AgentPlan] | None:
    target = Target(app, None)
    plan = app_mcp.plan_removal(target)
    return (target, plan) if plan.changes or app_mcp.removal_notes(target) else None


def probe(app: str, hosts: tuple[str, ...]) -> AppPlan | None:
    """The plan of one app, or ``None`` when it cannot be planned; the plan step says why."""
    try:
        return _build(app, hosts, explicit=False, user=None)
    except (app_mcp.InputError, app_mcp.AppError, agents.AgentConfigError):
        return None


def _build(app: str, hosts: tuple[str, ...], *, explicit: bool, user: str | None) -> AppPlan:
    return app_mcp.build_plan(
        Target(app, None),
        hosts,
        explicit=explicit,
        user=user,
        renew=False,
        url=None,
        profile=None,
        environment_file=None,
        forget_environment=False,
    )


def plan(
    mode: Mode,
    *,
    hosts: tuple[str, ...],
    explicit: bool,
    chosen: tuple[str, ...] | None,
    accounts: Mapping[str, str],
    removes_cli: bool,
) -> AppChanges:
    """Setup writes the ``chosen`` apps on ``hosts`` and removes the other ones; without a
    choice it keeps the apps that are set up. Update writes each app that is set up on its own
    agents. Uninstall of the CLI removes every app."""
    if not agents.available():
        return AppChanges()
    names = _names(None if mode is Mode.UNINSTALL else "mcp")
    plans: list[AppPlan] = []
    removals: list[tuple[Target, AgentPlan]] = []
    errors: list[tuple[str, str]] = []
    for app in names:
        try:
            if mode is Mode.UNINSTALL:
                if removes_cli and (found := _removal(app)):
                    removals.append(found)
                continue
            owned = _owned(app)
            kept = mode is Mode.UPDATE or chosen is None
            # Entries of a deployed app come from ``mcp setup --url``; this step writes local ones.
            if kept and owned and agents.has_http_entries(_owner(app)):
                continue
            if mode is Mode.UPDATE:
                if owned:
                    plans.append(_build(app, owned, explicit=False, user=None))
                continue
            wanted = bool(owned) if chosen is None else app in chosen
            if wanted and hosts:
                user = accounts.get(app) or None
                plans.append(_build(app, hosts, explicit=explicit, user=user))
            elif owned and (found := _removal(app)):
                removals.append(found)
        except (app_mcp.InputError, app_mcp.AppError, agents.AgentConfigError) as exc:
            errors.append((app, _with_fix(app, str(exc))))
    warnings = tuple(f"{p.target.app}: {text}" for p in plans for text in p.warnings)
    warnings += tuple(f"{app}: {message}" for app, message in errors)
    return AppChanges(tuple(plans), tuple(removals), warnings, tuple(errors))


def _with_fix(app: str, error: str) -> str:
    command = app_mcp.setup_command(Target(app, None))
    if "--user" in error:
        command += " --user ACCOUNT"
    return f"{error} Run: {command}"


def apply(changes: AppChanges) -> list[AppRun]:
    """Each app on its own: an error in one app does not stop the next one."""
    runs = [
        AppRun(app, AgentResult((), (), error=message), None, ()) for app, message in changes.errors
    ]
    for plan_ in changes.plans:
        app = plan_.target.app
        if not app_mcp.changes(plan_):
            continue
        result = app_mcp.apply_plan(
            plan_, user=plan_.user, profile=None, retry=app_mcp.setup_command(plan_.target)
        )
        if result.error:
            result = replace(result, error=_with_fix(app, result.error))
        runs.append(AppRun(app, result, plan_, () if result.error else plan_.after))
    for target, _ in changes.removals:
        notes = app_mcp.removal_notes(target)
        result = app_mcp.apply_removal(target)
        runs.append(AppRun(target.app, result, None, () if result.error else notes))
    return runs


def records(changes: AppChanges, runs: list[AppRun]) -> list[dict]:
    """The ``apps`` of ``--json``, as ``stackemic mcp setup --json`` gives them."""
    results = {run.app: run.result for run in runs}
    found = [app_mcp.record(p, results.get(p.target.app)) for p in changes.plans]
    found += [
        app_mcp.removal_record(target, removal, results.get(target.app))
        for target, removal in changes.removals
    ]
    for app, message in changes.errors:
        found.append({"app": app, "agents": {"error": message}})
    return found


__all__ = ["AppChanges", "AppRun", "apply", "installed", "plan", "probe", "records"]
