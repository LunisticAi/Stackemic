"""``stackemic mcp setup | remove | config | serve``.

``setup``, ``remove``, and ``config`` run in the outer CLI, which writes the coding agents. They
enter the environment of the application through :mod:`stackemic.tooling.app_mcp`.
"""

from __future__ import annotations

import json
import sys
from argparse import Namespace
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from stackemic.tooling import agents, app_mcp
from stackemic.tooling.app_mcp import AppPlan, Target
from stackemic.tooling.terminal import no_input_message, prompt_blocker

SETUP_CANCELLED = "MCP setup cancelled. Nothing was changed."
REMOVE_CANCELLED = "MCP removal cancelled. Nothing was changed."


class _Cancelled(Exception):
    pass


@dataclass
class _Outcome:
    """What the run did, for the exit code and for ``--json``."""

    apps: list[dict[str, Any]]
    warnings: list[str]
    notes: list[str]
    error: str | None = None
    code: int = 0


def _serve(args: Namespace) -> int:
    if str(getattr(args, "transport", "stdio")).strip() != "stdio":
        print("Error: stackemic mcp serve only supports --transport stdio.")
        return 1
    from stackemic.adapters.fastmcp.launcher import main

    return main(["--app", args.app_ref, "--server", args.server])


def _error(message: str) -> None:
    sys.stdout.flush()
    print(f"Error: {message}", file=sys.stderr, flush=True)


def _warn(message: str) -> None:
    sys.stdout.flush()
    print(f"Warning: {message}", file=sys.stderr, flush=True)


def _guarded(run: Callable[[], int], fail: Callable[[str, int], int]) -> int:
    """Turn each refusal into one message and its exit code."""
    try:
        return run()
    except app_mcp.InputError as exc:
        return fail(str(exc), 2)
    except (
        app_mcp.AppError,
        agents.AgentsUnavailable,
        agents.AgentConfigError,
        LookupError,
        RuntimeError,
        ValueError,
        OSError,
    ) as exc:
        return fail(str(exc), 1)


def _title(target: Target) -> str:
    return target.app if target.project is None else f"{target.app} (checkout {target.project})"


def _default_hosts(targets: tuple[Target, ...]) -> tuple[str, ...]:
    """The agents that have the entries now; without any, the installed agents."""
    owned = {
        host
        for target in targets
        for host in agents.owned_hosts(
            agents.owner_for(target.app, development=target.project is not None)
        )
    }
    if owned:
        return tuple(host for host in agents.HOST_IDS if host in owned)
    from stackemic.tooling.setup.ui import default_agents

    return default_agents(agents.detect_agents())


def _build(
    args: Namespace, targets: tuple[Target, ...], hosts: tuple[str, ...], user: str | None
) -> list[AppPlan]:
    if not hosts:
        raise app_mcp.AppError("No coding agent was found. Name one with --agents IDS.")
    return [
        app_mcp.build_plan(
            target,
            hosts,
            explicit=args.agents is not None,
            user=user,
            renew=args.renew,
            url=args.url,
            profile=args.profile,
            environment_file=args.environment_file,
            forget_environment=args.no_environment_file,
        )
        for target in targets
    ]


def _show_plan(ui: Any, plan: AppPlan) -> None:
    ui.message(_title(plan.target))
    rows = app_mcp.credential_rows(plan)
    if rows:
        ui.message("Credentials:")
        for server, action, detail in rows:
            ui.message(f"  {server:<9} {action:<8} {detail}")
    if plan.agents.changes:
        ui.agent_plan("Agents", plan.agents.changes)
    for note in plan.notes:
        ui.message(note)


def _show_plans(ui: Any, plans: list[AppPlan], outcome: _Outcome) -> None:
    for plan in plans:
        _show_plan(ui, plan)
    for plan in plans:
        for warning in plan.warnings:
            _warn(warning)
    outcome.warnings = [text for plan in plans for text in plan.warnings]
    outcome.notes = [text for plan in plans for text in plan.notes]
    if not any(map(app_mcp.changes, plans)):
        ui.message(app_mcp.NOTHING_TO_CHANGE)


def _apply(args: Namespace, ui: Any, plans: list[AppPlan], outcome: _Outcome) -> None:
    for plan in plans:
        result = None
        if app_mcp.changes(plan):
            result = app_mcp.apply_plan(
                plan,
                user=args.user or plan.user,
                profile=args.profile,
                retry=app_mcp.setup_command(plan.target),
            )
        outcome.apps.append(app_mcp.record(plan, result))
        if result is not None:
            ui.agents_finished(result if result.next_steps or result.error else _hinted(result))
            if result.error:
                outcome.code, outcome.error = 1, result.error
                if args.json:
                    continue
                _error(result.error)
                continue
        for line in plan.after:
            ui.message(line)


def _hinted(result: agents.AgentResult) -> agents.AgentResult:
    from dataclasses import replace

    wrote = any(row.action in {"create", "update", "adopt", "remove"} for row in result.changes)
    return replace(result, next_steps=(app_mcp.RELOAD_HINT,)) if wrote else result


def _interface(args: Namespace, interactive: bool) -> Any:
    from stackemic.tooling.commands.setup import _interface as setup_interface

    return setup_interface(args, interactive)


def _ask_and_plan(
    args: Namespace, ui: Any, targets: tuple[Target, ...], outcome: _Outcome
) -> list[AppPlan]:
    """The questions, then the plan: Agents, Account, Plan. ``Set up`` follows. Back goes one
    step back and keeps each answer."""
    from stackemic.tooling.setup.ui import BACK, decision_detail

    found = () if args.agents is not None else agents.detect_agents()
    hosts = tuple(args.agents) if args.agents is not None else _default_hosts(targets)
    accounts: dict[str, str] = {}
    stage, going_back = "agents" if args.agents is None else "account", False
    while True:
        plans: list[AppPlan] = []
        asks: list[AppPlan] = []
        if stage != "agents":
            plans = [
                _build(args, (target,), hosts, args.user or accounts.get(target.app) or None)[0]
                for target in targets
            ]
            asks = [p for p in plans if args.user is None and (p.credentials or p.user)]
        stages = [] if args.agents is not None else ["agents"]
        # Before the first plan exists, the Account step counts only when it can be needed.
        if asks or (stage == "agents" and args.user is None and args.url is None):
            stages.append("account")
        stages += ["plan", "run"]
        if stage not in stages:
            stage = stages[stages.index("plan") - 1] if going_back and len(stages) > 2 else "plan"
            going_back = False
        number, total = stages.index(stage) + 1, len(stages)
        previous = stages[max(stages.index(stage) - 1, 0)]
        going_back = False
        if stage == "agents":
            ui.step(number, total, "Agents")
            chosen = ui.choose_agents(found, hosts)
            if chosen is None:
                raise _Cancelled
            if chosen is BACK:
                continue
            hosts, stage = chosen, "account"
        elif stage == "account":
            ui.step(number, total, "Account")
            for plan in asks:
                answer = ui.ask_account(plan.target.app, accounts.get(plan.target.app, ""))
                if answer is None:
                    raise _Cancelled
                if answer is BACK:
                    stage, going_back = previous, True
                    break
                accounts[plan.target.app] = answer
            else:
                stage = "plan"
        else:
            ui.step(number, total, "Plan")
            _show_plans(ui, plans, outcome)
            if args.dry_run or not any(map(app_mcp.changes, plans)):
                return plans
            detail = decision_detail(entries=sum(len(p.agents.changes) for p in plans))
            decision = ui.decide("Set up", detail, back=len(stages) > 2, recheck=False)
            if decision == "back":
                stage, going_back = previous, True
                continue
            if decision != "run":
                raise _Cancelled
            ui.step(number + 1, total, "Set up")
            return plans


def _check_setup_url(args: Namespace) -> None:
    local = args.user or args.renew or args.profile or args.environment_file
    app_mcp.check_url_options(args.url, local_options=bool(local or args.no_environment_file))


def _setup(args: Namespace) -> int:
    outcome = _Outcome([], [], [])

    def fail(message: str, code: int) -> int:
        outcome.error, outcome.code = message, code
        if not args.json:
            _error(message)
        return _finish(args, outcome)

    def run() -> int:
        _check_setup_url(args)
        targets = app_mcp.resolve_targets(args.app_ref, Path.cwd())
        blocker = prompt_blocker(yes=args.yes, json_output=args.json)
        if blocker is not None and not (args.yes or args.dry_run):
            return fail(no_input_message(blocker), 2)
        interactive = blocker is None
        ui = _interface(args, interactive)
        if interactive:
            try:
                plans = _ask_and_plan(args, ui, targets, outcome)
            except _Cancelled:
                print(SETUP_CANCELLED, file=sys.stderr)
                return 2
        else:
            hosts = tuple(args.agents) if args.agents is not None else _default_hosts(targets)
            plans = _build(args, targets, hosts, args.user)
            _show_plans(ui, plans, outcome)
        if args.dry_run:
            outcome.apps = [app_mcp.record(plan, None) for plan in plans]
        else:
            _apply(args, ui, plans, outcome)
        return _finish(args, outcome)

    return _guarded(run, fail)


def _remove(args: Namespace) -> int:
    outcome = _Outcome([], [], [])

    def fail(message: str, code: int) -> int:
        outcome.error, outcome.code = message, code
        if not args.json:
            _error(message)
        return _finish(args, outcome)

    def run() -> int:
        targets = app_mcp.resolve_targets(args.app_ref, Path.cwd())
        blocker = prompt_blocker(yes=args.yes, json_output=args.json)
        if blocker is not None and not (args.yes or args.dry_run):
            return fail(no_input_message(blocker), 2)
        interactive = blocker is None and not args.dry_run
        ui = _interface(args, interactive)
        found = [
            (target, app_mcp.plan_removal(target), app_mcp.removal_notes(target))
            for target in targets
        ]
        for target, plan, _ in found:
            ui.message(_title(target))
            if plan.changes:
                ui.agent_plan("Agents", plan.changes)
        pending = any(plan.changes or notes for _, plan, notes in found)
        if not pending:
            ui.message(app_mcp.NOTHING_TO_CHANGE)
        if interactive and pending:
            if ui.decide("Remove", "", back=False, recheck=False) != "run":
                print(REMOVE_CANCELLED, file=sys.stderr)
                return 2
        for target, plan, notes in found:
            result = None
            if not args.dry_run and (plan.changes or notes):
                result = app_mcp.apply_removal(target)
            outcome.apps.append(app_mcp.removal_record(target, plan, result))
            if result is None:
                continue
            if result.changes or result.error:
                ui.agents_finished(result)
            if result.error:
                outcome.error, outcome.code = result.error, 1
                if not args.json:
                    _error(result.error)
                continue
            outcome.notes.extend(notes)
            for line in notes:
                ui.message(line)
        return _finish(args, outcome)

    return _guarded(run, fail)


def _finish(args: Namespace, outcome: _Outcome) -> int:
    if args.json:
        payload = {
            "error": outcome.error,
            "dry_run": bool(args.dry_run),
            "exit_code": outcome.code,
            "warnings": outcome.warnings,
            "notes": outcome.notes,
            "apps": outcome.apps,
        }
        print(json.dumps(payload, indent=2))
    return outcome.code


def _config(args: Namespace) -> int:
    def fail(message: str, code: int) -> int:
        _error(message)
        return code

    def run() -> int:
        app_mcp.check_url_options(args.url, local_options=args.profile is not None)
        targets = app_mcp.resolve_targets(args.app_ref, Path.cwd())
        servers: list[agents.Server] = []
        for target in targets:
            state = app_mcp.read_state(target, profile=args.profile, environment_file=None)
            servers += app_mcp.entries(target, state, url=args.url)
            missing = [s for s in state.servers if s.needs_credential and not s.credential_ready]
            if missing and args.url is None:
                _warn(
                    f"No credential for {', '.join(s.server for s in missing)} yet. Run: "
                    f"{app_mcp.setup_command(target)}"
                )
        print(agents.entries_text(args.host, servers))
        return 0

    return _guarded(run, fail)


def handle_mcp(args: Namespace) -> int:
    handler = {"serve": _serve, "setup": _setup, "remove": _remove, "config": _config}.get(
        args.mcp_cmd
    )
    if handler is None:
        print(f"Error: Unknown mcp subcommand '{args.mcp_cmd}'.")
        return 1
    return handler(args)


__all__ = ["handle_mcp"]
