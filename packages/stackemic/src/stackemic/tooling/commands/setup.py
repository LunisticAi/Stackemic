"""``stackemic setup``, ``update``, and ``uninstall``: the global Stackemic tools."""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import sys
import time
from argparse import Namespace
from collections.abc import Callable, Sequence
from dataclasses import asdict, replace
from pathlib import Path

import platformdirs

from stackemic.tooling import agents
from stackemic.tooling.agents import Agent, AgentPlan, AgentResult
from stackemic.tooling.setup import apps as app_setup
from stackemic.tooling.setup.bootstrap import handoff_command, has_rich_ui, run_handoff
from stackemic.tooling.setup.components import CLI, MCP, Environment, detect
from stackemic.tooling.setup.installers import (
    Context,
    Outcome,
    Sources,
    StepResult,
    execute,
    unavailable_artifacts,
)
from stackemic.tooling.setup.plan import (
    Mode,
    Plan,
    Selection,
    build_plan,
    build_uninstall_plan,
    default_selection,
)
from stackemic.tooling.setup.probe import SystemProbe
from stackemic.tooling.setup.release import current_version
from stackemic.tooling.setup.requirements import UV, check_requirements
from stackemic.tooling.setup.state import (
    AgentChoice,
    SetupState,
    capture,
    load_state,
    remove_empty_folders,
    save_state,
)
from stackemic.tooling.setup.ui import (
    BACK,
    RUN_TITLES,
    PlainUI,
    QuietUI,
    SetupUI,
    cancel_lines,
    decision_detail,
    decision_word,
    default_agents,
    exit_code,
)
from stackemic.tooling.terminal import no_input_message, prompt_blocker

_CANCELLED = 2
_SETUP_LOG = re.compile(r"^(setup|update|uninstall)-\S+\.log$")


def _cache_dir() -> Path:
    return Path(platformdirs.user_cache_dir("stackemic", appauthor=False)) / "setup"


def _state_path() -> Path:
    return Path(platformdirs.user_data_dir("stackemic", appauthor=False)) / "setup" / "state.json"


def _log_path(mode: Mode) -> Path:
    directory = Path(platformdirs.user_log_dir("stackemic", appauthor=False))
    directory.mkdir(parents=True, exist_ok=True)
    return directory / f"{mode.value}-{time.strftime('%Y%m%d-%H%M%S')}.log"


def _sources(args: Namespace) -> tuple[Sources, str]:
    """Return the artifact sources and the target release. Raise ``ValueError`` if invalid."""
    if args.command == Mode.UNINSTALL.value:
        return Sources(), ""
    vsix = Path(args.vsix).expanduser().resolve() if args.vsix else None
    if vsix is not None and not vsix.is_file():
        raise ValueError(f"VSIX not found: {vsix}")
    if not args.source:
        return Sources(vsix=vsix), str(current_version())
    checkout = Path(args.source).expanduser().resolve()
    version_file = checkout / "version.txt"
    if not (checkout / "packages/distributions/stackemic/pyproject.toml").is_file():
        raise ValueError(f"not a Stackemic checkout: {checkout}")
    if not version_file.is_file():
        raise ValueError(f"the checkout has no version.txt: {checkout}")
    key = hashlib.sha256(str(checkout).encode("utf-8")).hexdigest()[:12]
    wheelhouse = _cache_dir() / "wheelhouse" / key
    target = version_file.read_text(encoding="utf-8").strip()
    return Sources(checkout=checkout, vsix=vsix, wheelhouse=wheelhouse), target


def _forwarded_arguments(args: Namespace) -> list[str]:
    """Rebuild the command options for the ``uvx`` handoff."""
    forwarded = [flag for flag, on in (("--yes", args.yes), ("--dry-run", args.dry_run)) if on]
    if args.json:
        forwarded.append("--json")
    for flag, values in (
        ("--only", args.only),
        ("--skip", args.skip),
    ):
        if values is not None:
            forwarded.extend([flag, ",".join(values)])
    if getattr(args, "vsix", None):
        forwarded.extend(["--vsix", str(Path(args.vsix).expanduser().resolve())])
    for flag, values, none_flag in (
        ("--agents", getattr(args, "agents", None), getattr(args, "no_agents", False)),
        ("--skills", getattr(args, "skills", None), getattr(args, "no_skills", False)),
        ("--apps", getattr(args, "apps", None), getattr(args, "no_apps", False)),
    ):
        if none_flag:
            forwarded.append(f"--no-{flag.removeprefix('--')}")
        elif values is not None:
            forwarded.extend([flag, ",".join(values)])
    return forwarded


def _flag_selection(args: Namespace, defaults: Selection, mode: Mode) -> Selection:
    components = set(args.only) if args.only is not None else set(defaults.components)
    components -= set(args.skip or ())
    if mode is Mode.SETUP:
        components.add(CLI)
    return Selection(
        frozenset(components),
        _flag_ids(getattr(args, "agents", None), getattr(args, "no_agents", False)),
        _flag_ids(getattr(args, "skills", None), getattr(args, "no_skills", False)),
        _flag_ids(getattr(args, "apps", None), getattr(args, "no_apps", False)),
    )


def _flag_ids(values: Sequence[str] | None, none: bool) -> tuple[str, ...] | None:
    """``--no-X`` gives none, ``--X IDS`` exactly those, no flag the defaults (``None``)."""
    if none:
        return ()
    return None if values is None else tuple(values)


def _detect_agents(mode: Mode) -> tuple[Agent, ...]:
    """The coding agents, for the Agents step of setup. Empty without setmyvibe."""
    if mode is not Mode.SETUP or not agents.available():
        return ()
    try:
        return agents.detect_agents()
    except agents.AgentConfigError:
        return ()


_DEVELOPER = f"mcp:{agents.DEVELOPER_SERVER}"


def _skill_ids(selection: Selection) -> tuple[str, ...]:
    available = tuple(skill.id for skill in agents.available_skills())
    return available if selection.skills is None else selection.skills


def _agent_choice(
    mode: Mode, selection: Selection, found: Sequence[Agent], saved: AgentChoice | None
) -> AgentChoice | None:
    """What the coding agents have after the run; ``None`` means nothing.

    Setup takes the answers (the MCP server stays for an MCP server that setup gave
    earlier); every skill selected is saved as ``None``, so later releases add their new
    skills. Update keeps the saved choice. Uninstall drops the server with the MCP server and
    the skills with the CLI.
    """
    if mode is Mode.UPDATE:
        return saved
    if mode is Mode.SETUP:
        chosen = selection.agents if selection.agents is not None else default_agents(found)
        if not chosen:
            return None
        every = {skill.id for skill in agents.available_skills()}
        skills = selection.skills
        if skills is not None and set(skills) == every:
            skills = None
        server = MCP in selection.components or bool(saved and saved.server)
        return AgentChoice(tuple(chosen), server, skills)
    if saved is None:
        return None
    server = saved.server and MCP not in selection.components
    skills = () if CLI in selection.components else saved.skills
    return AgentChoice(saved.agents, server, skills) if server or skills != () else None


def _agent_plan(
    mode: Mode,
    environment: Environment,
    selection: Selection,
    choice: AgentChoice | None,
    windows: bool,
) -> tuple[AgentPlan | None, tuple[str, ...]]:
    """What setmyvibe changes in the coding agents, and the warnings about it.

    Setup and update write exactly ``choice``: the developer MCP server and the skills on its
    agents; every other entry of setup is removed. So update also writes an entry that setup
    could not write. Uninstall removes the MCP entries with the MCP server and the skills
    with the CLI, from every agent that has them.
    """
    if not agents.available():
        note = "Coding agents are not configured: " + agents.INSTALL_HINT
        return None, (note,) if mode is Mode.SETUP else ()
    try:
        if mode is Mode.UPDATE and choice is None:
            # Without the choice of setup, update cannot know what is wanted: it changes
            # nothing, and never removes an entry.
            return None, ()
        owned = agents.owned_resources(agents.OWNER)
        if mode is Mode.UNINSTALL and not owned:
            return None, ()
        available = [skill.id for skill in agents.available_skills()]
        if mode is Mode.UNINSTALL:
            server_hosts = () if MCP in selection.components else owned.get(_DEVELOPER, ())
            skills = {
                skill: hosts
                for resource, hosts in owned.items()
                if (skill := resource.removeprefix("skill:")) != resource
                and skill in available
                and CLI not in selection.components
            }
        elif choice is None:
            server_hosts, skills = (), {}
        else:
            server_hosts = choice.agents if choice.server else ()
            wanted = available if choice.skills is None else choice.skills
            skills = {skill: choice.agents for skill in wanted if skill in available}
        server = None
        if server_hosts:
            if environment.tool_bin_dir is None:
                note = "Coding agents are not configured: the uv tool bin folder is unknown."
                return None, (note,)
            server = agents.developer_server(environment.tool_bin_dir, windows=windows)
        plan = agents.plan_resources(agents.OWNER, server, server_hosts, skills)
        return (plan if plan.changes else None), ()
    except (agents.AgentConfigError, agents.AgentsUnavailable) as exc:
        return None, (f"Coding agents are not configured: {exc}",)


def _apply_agents(plan: Plan, results: Sequence[StepResult]) -> AgentResult | None:
    """Apply the agent plan after the component steps. A failed MCP server skips it."""
    if plan.agents is None or not plan.agents.changes:
        return None
    if plan.mode is not Mode.UNINSTALL:
        failed = {Outcome.FAILED, Outcome.BLOCKED}
        if any(r.component == MCP and r.outcome in failed for r in results):
            return AgentResult(
                plan.agents.changes,
                (),
                error="The MCP server is not installed, so no coding agent was configured.",
            )
    retry = "stackemic uninstall" if plan.mode is Mode.UNINSTALL else "stackemic update"
    return agents.apply(plan.agents, retry=retry)


def _merged(results: Sequence[AgentResult | None]) -> AgentResult | None:
    """One result for the agents line of the summary."""
    found = [result for result in results if result is not None]
    if not found:
        return None
    errors = " ".join(result.error for result in found if result.error)
    changes = tuple(change for result in found for change in result.changes)
    return AgentResult(changes, (), error=errors or None)


def _agent_exit_code(result: AgentResult | None) -> int:
    return 1 if result is not None and result.error else 0


def _interface(args: Namespace, interactive: bool) -> SetupUI:
    if args.json:
        return QuietUI()
    if interactive and has_rich_ui():
        from stackemic.tooling.setup.ui_rich import RichUI

        return RichUI()
    return PlainUI(interactive=interactive)


def _wizard_stages(
    mode: Mode,
    found: Sequence[Agent],
    chosen_agents: tuple[str, ...],
    apps: Sequence[str],
) -> list[str]:
    """The steps of the interactive run, in order, for the current answers."""
    stages = ["components"]
    if mode is Mode.SETUP and any(agent.configurable for agent in found):
        stages.append("agents")
        if agents.available_skills():
            stages.append("skills")
    if mode is Mode.SETUP and apps:
        stages.append("apps")
    return [*stages, "plan", "run"]


def _wizard(
    ui: SetupUI,
    environment: Environment,
    selection: Selection,
    mode: Mode,
    *,
    found: Sequence[Agent],
    build: Callable[[Environment, Selection], Plan],
    recheck: Callable[[], Environment],
    dry_run: bool,
    accounts: dict[str, str],
) -> tuple[Environment, Plan] | None:
    """Ask first, then show the plan: components, agents, skills, apps, plan, run. ``None``
    cancels.

    The Agents step comes only in setup, when an agent can be configured; the Skills step
    when at least one agent is chosen, the Apps step when also an installed app has MCP servers.
    The accounts of the apps go into ``accounts``. Back goes one step back, and every answer stays.
    """
    stage = "components"
    chosen_agents = selection.agents if selection.agents is not None else default_agents(found)
    chosen_skills = _skill_ids(selection)
    apps = app_setup.installed() if mode is Mode.SETUP else ()
    chosen_apps = apps if selection.apps is None else selection.apps
    going_back = False
    while True:
        stages = _wizard_stages(mode, found, chosen_agents, apps)
        if stage not in stages:
            stage = "plan"
        number, total = stages.index(stage) + 1, len(stages)
        previous = stages[stages.index(stage) - 1] if stage != "components" else stage
        if stage == "components":
            ui.step(number, total, "Components")
            chosen = ui.choose_components(environment, selection, mode)
            if chosen is None:
                return None
            selection = replace(selection, components=chosen)
            stage = stages[1]
            continue
        if stage in ("skills", "apps") and not chosen_agents:
            # No agent gets skills or apps: pass over the step in the direction of travel.
            stage = "agents" if going_back else stages[stages.index(stage) + 1]
            continue
        going_back = False
        if stage in ("agents", "skills"):
            ui.step(number, total, stage.capitalize())
            if stage == "agents":
                answer = ui.choose_agents(found, chosen_agents)
            else:
                answer = ui.choose_skills(agents.available_skills(), chosen_skills)
            if answer is None:
                return None
            if answer is BACK:
                stage, going_back = previous, True
                continue
            if stage == "agents":
                chosen_agents = tuple(answer)
            else:
                chosen_skills = tuple(answer)
            selection = replace(selection, agents=chosen_agents, skills=chosen_skills)
            stage = stages[stages.index(stage) + 1]
            continue
        if stage == "apps":
            ui.step(number, total, "Apps")
            picked = ui.choose_apps(apps, chosen_apps)
            if picked is None:
                return None
            if picked is BACK:
                stage, going_back = previous, True
                continue
            chosen_apps = tuple(picked)
            selection = replace(selection, apps=chosen_apps)
            answered = _ask_accounts(ui, chosen_apps, chosen_agents, accounts)
            if answered is None:
                return None
            if answered:
                stage = "plan"
            continue
        plan = build(environment, selection)
        ui.step(number, total, "Plan")
        ui.plan(plan)
        if dry_run:
            return environment, plan
        decision = ui.decide(
            decision_word(plan), decision_detail(len(plan.runnable), plan.agent_writes)
        )
        if decision == "run":
            if plan.runnable or plan.agent_writes:
                ui.step(total, total, RUN_TITLES[mode])
            return environment, plan
        if decision == "cancel":
            return None
        if decision == "back":
            stage, going_back = previous, True
        else:
            environment = recheck()


def _ask_accounts(
    ui: SetupUI, apps: Sequence[str], hosts: tuple[str, ...], accounts: dict[str, str]
) -> bool | None:
    """The account of each app that gets a new credential. ``False`` goes back to the apps,
    ``None`` cancels."""
    for app in apps:
        found = app_setup.probe(app, hosts)
        if found is None or not found.credentials:
            continue
        answer = ui.ask_account(app, accounts.get(app, ""))
        if answer is None:
            return None
        if answer is BACK:
            return False
        accounts[app] = answer
    return True


def _clean(log_path: Path) -> None:
    """Remove the files of setup after a complete uninstall. The current log stays."""
    cache = _cache_dir()
    shutil.rmtree(cache, ignore_errors=True)
    remove_empty_folders(cache.parent, levels=1)
    for old in log_path.parent.iterdir():
        if old != log_path and old.is_file() and _SETUP_LOG.match(old.name):
            old.unlink(missing_ok=True)


def _report(
    args: Namespace,
    plan: Plan | None,
    environment: Environment | None,
    results: list[StepResult],
    log: Path | None,
    code: int,
    state: SetupState | None = None,
    error: str | None = None,
    agent_result: AgentResult | None = None,
    app_records: list[dict] | None = None,
) -> int:
    if args.json:
        payload = {
            "error": error,
            "mode": plan.mode.value if plan else args.command,
            "target": (plan.target or None) if plan else None,
            "dry_run": bool(args.dry_run),
            "requirements": (
                {key: asdict(value) for key, value in environment.requirements.items()}
                if environment
                else {}
            ),
            "plan": [asdict(step) for step in plan.steps] if plan else [],
            "results": [asdict(result) for result in results],
            "warnings": list(plan.warnings) if plan else [],
            "log": str(log) if log else None,
            "state": sorted(state.components) if state else [],
            "agents": {
                "plan": [asdict(row) for row in plan.agents.changes]
                if plan and plan.agents
                else [],
                "results": [asdict(row) for row in agent_result.changes] if agent_result else [],
                "error": agent_result.error if agent_result else None,
                "next_steps": list(agent_result.next_steps) if agent_result else [],
            },
            "apps": app_records or [],
            "exit_code": code,
        }
        print(json.dumps(payload, indent=2, sort_keys=True, default=str))
    return code


def _run(args: Namespace, mode: Mode) -> int:
    probe = SystemProbe()
    blocker = prompt_blocker(yes=args.yes, json_output=args.json)
    interactive = blocker is None
    if blocker is not None and not (args.yes or args.dry_run):
        message = no_input_message(blocker)
        print(message, file=sys.stderr)
        return _report(args, None, None, [], None, _CANCELLED, error=message)
    handoff = handoff_command(
        probe,
        command=mode.value,
        arguments=_forwarded_arguments(args),
        interactive=interactive,
        from_checkout=bool(getattr(args, "source", None)),
    )
    if handoff is not None:
        return run_handoff(handoff)
    state_path = _state_path()
    try:
        sources, target = _sources(args)
        state = load_state(state_path)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return _report(args, None, None, [], None, _CANCELLED, error=str(exc))

    ui = _interface(args, interactive)
    ui.header(mode, target)
    with ui.checking():
        requirements = check_requirements(probe)
        environment = detect(probe, requirements) if requirements[UV].ok else None
    if environment is None:
        message = f"{requirements[UV].summary}. {requirements[UV].hint}"
        ui.message(message)
        return _report(
            args, None, Environment(requirements, {}), [], None, _CANCELLED, error=message
        )

    found_agents = _detect_agents(mode)
    windows = probe.system == "windows"

    def defaults(found: Environment) -> Selection:
        if mode is Mode.UNINSTALL:
            return Selection(frozenset(state.components))
        return default_selection(found, mode)

    accounts: dict[str, str] = {}
    app_changes = app_setup.AppChanges()

    def build(found: Environment, chosen: Selection) -> Plan:
        nonlocal app_changes
        if mode is Mode.UNINSTALL:
            plan = build_uninstall_plan(found, state.components, chosen)
        else:
            plan = build_plan(
                found, chosen, mode=mode, target=target, unavailable=unavailable_artifacts(sources)
            )
        choice = _agent_choice(mode, chosen, found_agents, state.agents)
        agent_plan, notes = _agent_plan(mode, found, chosen, choice, windows)
        app_changes = app_setup.plan(
            mode,
            hosts=choice.agents if choice else (),
            explicit=chosen.agents is not None,
            chosen=chosen.apps,
            accounts=accounts,
            removes_cli=CLI in chosen.components,
        )
        return replace(
            plan,
            agents=agent_plan,
            agent_choice=choice,
            apps=app_changes.plans,
            app_removals=app_changes.removals,
            warnings=(*plan.warnings, *notes, *app_changes.warnings),
        )

    def recheck() -> Environment:
        with ui.checking():
            return detect(probe, check_requirements(probe))

    selection = _flag_selection(args, defaults(environment), mode)
    if interactive:
        answer = _wizard(
            ui,
            environment,
            selection,
            mode,
            found=found_agents,
            build=build,
            recheck=recheck,
            dry_run=args.dry_run,
            accounts=accounts,
        )
        if answer is None:
            for line in cancel_lines(mode, environment):
                ui.message(line)
            return _CANCELLED
        environment, plan = answer
    else:
        plan = build(environment, selection)
        ui.plan(plan)
    if args.dry_run:
        records = app_setup.records(app_changes, [])
        return _report(args, plan, environment, [], None, 0, state, app_records=records)

    if mode is not Mode.UNINSTALL:
        for step in plan.runnable:
            state.record(step.component, capture(probe, environment, step.component))
    state.agents = plan.agent_choice
    save_state(state_path, state)
    log_path = _log_path(mode)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("w", encoding="utf-8") as log:
        context = Context(probe, sources, target, _cache_dir(), log, environment.server_python)
        results = execute(
            plan,
            context,
            lambda: detect(probe, check_requirements(probe)),
            on_step=ui.step_started,
            on_result=ui.step_finished,
        )
    agent_result = _apply_agents(plan, results)
    if agent_result is not None:
        ui.agents_finished(agent_result)
    app_runs = app_setup.apply(app_changes)
    for run in app_runs:
        ui.message(run.app)
        ui.agents_finished(run.result)
    state.forget_reversed(detect(probe, check_requirements(probe)))
    save_state(state_path, state)
    if mode is Mode.UNINSTALL and not state.components and not _agents_left():
        _clean(log_path)
    every = [agent_result, *(run.result for run in app_runs)]
    ui.summary(plan, results, log_path, _merged(every))
    for run in app_runs:
        if run.after:
            ui.message(f"{run.app}:")
            for line in run.after:
                ui.message(f"  {line}")
    code = max(exit_code(results), *map(_agent_exit_code, every))
    records = app_setup.records(app_changes, app_runs)
    return _report(
        args, plan, environment, results, log_path, code, state, None, agent_result, records
    )


def _agents_left() -> bool:
    """True when a coding agent still has an entry that setup wrote."""
    if not agents.available():
        return False
    try:
        return bool(agents.owned_hosts(agents.OWNER))
    except agents.AgentConfigError:
        return True


def handle_setup(args: Namespace) -> int:
    """Install the Stackemic CLI, the developer tools, and the VS Code extension, and give the
    developer MCP server to the coding agents."""
    return _run(args, Mode.SETUP)


def handle_update(args: Namespace) -> int:
    """Update every installed Stackemic tool to the newest release."""
    return _run(args, Mode.UPDATE)


def handle_uninstall(args: Namespace) -> int:
    """Bring every component back to its state before setup and remove the setup files."""
    return _run(args, Mode.UNINSTALL)


__all__ = ["handle_setup", "handle_uninstall", "handle_update"]
