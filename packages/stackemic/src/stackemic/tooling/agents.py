"""Coding agent configuration through setmyvibe.

This is the only Stackemic module that imports ``setmyvibe``, and it imports it only inside
functions: the core runtime never depends on it. ``stackemic-core[setup]`` installs it.

setmyvibe owns the knowledge of each agent (Claude Code, Codex, OpenCode, Pi, Cursor, GitHub
Copilot in VS Code): file paths, entry shapes, and safe atomic writes. It records what each
owner wrote and removes only that.

Owners:

- ``stackemic``: the developer MCP server and the agent skills that ``stackemic setup``
  installs. The skills ship in this package (``skills/``, copied from ``.agents/skills`` by
  ``tools/sync_packaged_skills.py``) and are copied into each agent: setup runs from uv's
  cache, so a link would break.
- ``stackemic-app-<app>`` and ``stackemic-checkout-<app>``: the MCP servers of one installed
  application or source checkout that ``stackemic mcp setup`` registers, so
  ``stackemic mcp remove`` removes exactly those.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Literal

OWNER = "stackemic"
DEVELOPER_SERVER = "stackemic-developer"
# The host ids of setmyvibe, in its order. A unit test keeps this equal to setmyvibe.
HOST_IDS = (
    "claude",
    "codex",
    "opencode",
    "pi",
    "cursor",
    "copilot",
    "antigravity",
    "kiro",
    "devin",
    "cline",
    "junie",
    "amp",
    "zed",
)
HostId = Literal[
    "claude",
    "codex",
    "opencode",
    "pi",
    "cursor",
    "copilot",
    "antigravity",
    "kiro",
    "devin",
    "cline",
    "junie",
    "amp",
    "zed",
]
INSTALL_HINT = "Install the setup extra: uv tool install 'stackemic-core[setup]'"
TOKEN_AS_TEXT = "it would store the token as text in its configuration"

_NAME = re.compile(r"[^a-z0-9-]+")


class AgentsUnavailable(RuntimeError):
    """setmyvibe is not installed in this environment."""


class AgentConfigError(RuntimeError):
    """setmyvibe refused or failed a change. The message says why and what to do."""


def _setmyvibe() -> Any:
    try:
        import setmyvibe
    except ImportError as exc:
        raise AgentsUnavailable(f"Agent configuration needs setmyvibe. {INSTALL_HINT}") from exc
    return setmyvibe


@contextmanager
def _configuration() -> Iterator[Any]:
    """The configuration stack of one setmyvibe session. A refused or failed operation
    raises ``AgentConfigError`` with the setmyvibe message."""
    from stackemic.core.errors.types import StackemicError

    sv = _setmyvibe()
    try:
        with sv.session() as owner:
            yield owner.configuration
    except StackemicError as exc:
        raise AgentConfigError(str(exc)) from exc


def available() -> bool:
    try:
        _setmyvibe()
    except AgentsUnavailable:
        return False
    return True


@dataclass(frozen=True)
class Agent:
    """One coding agent as setmyvibe finds it on this machine."""

    id: str
    label: str
    installed: bool
    configurable: bool
    version: str | None
    reasons: tuple[str, ...]
    executable: str | None = None


@dataclass(frozen=True)
class Server:
    """One MCP server entry: a stdio ``command`` or an HTTP ``url``, never both."""

    name: str
    command: str | None = None
    args: tuple[str, ...] = ()
    env: Mapping[str, str] = field(default_factory=dict)
    url: str | None = None
    # HTTP headers: a text, or a reference ``{"env": "NAME"}`` to a variable of the agent.
    headers: Mapping[str, str | Mapping[str, str]] = field(default_factory=dict)
    # The agents that keep this entry; ``None`` means every planned agent.
    hosts: tuple[str, ...] | None = None


@dataclass(frozen=True)
class SkillInfo:
    """One packaged agent skill."""

    id: str
    description: str


@dataclass(frozen=True)
class AgentChange:
    """One row of an agent plan: what setmyvibe does to one entry of one or more agents."""

    hosts: tuple[str, ...]
    resource: str
    action: str
    path: str
    reason: str = ""


@dataclass(frozen=True)
class AgentPlan:
    """A setmyvibe plan. ``operation`` and ``arguments`` rebuild it at apply time, and
    ``digest`` makes setmyvibe refuse the write when the plan changed since."""

    owner: str
    changes: tuple[AgentChange, ...]
    next_steps: tuple[str, ...]
    operation: Literal["apply", "remove"] | None = None
    arguments: Mapping[str, Any] = field(default_factory=dict)
    digest: str | None = None
    # The variables that the headers name. setmyvibe never reads their values.
    references: tuple[str, ...] = ()

    @property
    def writes(self) -> bool:
        return any(
            change.action in {"create", "update", "adopt", "remove"} for change in self.changes
        )

    @property
    def problems(self) -> tuple[AgentChange, ...]:
        return tuple(c for c in self.changes if c.action in {"blocked", "conflict"})


@dataclass(frozen=True)
class AgentResult:
    changes: tuple[AgentChange, ...]
    next_steps: tuple[str, ...]
    log: str | None = None
    error: str | None = None

    @property
    def ok(self) -> bool:
        return self.error is None


def owner_for(app: str, *, development: bool) -> str:
    """The owner of the server entries of one application, for example ``stackemic-app-shop``,
    or ``stackemic-checkout-shop`` for a source checkout."""
    kind = "checkout" if development else "app"
    return _NAME.sub("-", f"stackemic-{kind}-{app}".lower()).strip("-")


def detect_agents() -> tuple[Agent, ...]:
    """Every agent that setmyvibe knows, with what it found and why."""
    with _configuration() as configuration:
        detections = configuration.hosts()["detections"]
    return tuple(
        Agent(
            id=item["host_id"],
            label=item["display_name"],
            installed=item["installed"],
            configurable=item["configurable"],
            version=item["version"],
            reasons=tuple(item["reasons"]),
            executable=item["executable"],
        )
        for item in detections
    )


def vscode_install() -> str | None:
    """The VS Code executable that setmyvibe finds, also in the usual install folders when the
    ``code`` command is not on PATH. The GitHub Copilot CLI does not count."""
    for agent in detect_agents():
        if agent.id == "copilot" and agent.executable:
            if Path(agent.executable).stem.lower() == "code":
                return agent.executable
    return None


def _server(server: Server) -> dict[str, Any]:
    """The ``mcp`` item of a setmyvibe vibe document."""
    item: dict[str, Any] = {"name": server.name, "args": list(server.args), "env": dict(server.env)}
    if server.command is not None:
        item["command"] = server.command
    if server.url is not None:
        item["url"] = server.url
    if server.headers:
        item["headers"] = dict(server.headers)
    if server.hosts is not None:
        item["hosts"] = list(server.hosts)
    return item


def _references(servers: Sequence[Server]) -> tuple[str, ...]:
    """The variable names that the headers of ``servers`` name."""
    return tuple(
        sorted(
            {
                str(value["env"])
                for server in servers
                for value in server.headers.values()
                if isinstance(value, Mapping)
            }
        )
    )


@contextmanager
def _unset(names: Sequence[str]) -> Iterator[None]:
    """Without ``names`` in the environment for this block. setmyvibe writes the value of a set
    variable into an agent that has no syntax for a reference; unset, it blocks that agent."""
    removed = {name: os.environ.pop(name) for name in names if name in os.environ}
    try:
        yield
    finally:
        os.environ.update(removed)


def _plain(reason: str, references: Sequence[str]) -> str:
    """``reason`` for the user: an agent without a reference syntax would need the token."""
    if references and "has no environment-variable syntax" in reason:
        return TOKEN_AS_TEXT
    return reason


_URL_KEYS = frozenset({"url", "serverUrl"})


def _runs(before: object, command: str) -> bool:
    """True when an existing entry starts ``command``: an entry that an earlier Stackemic wrote
    with ``claude mcp add-json`` or ``codex mcp add`` at the same place."""
    if not isinstance(before, dict):
        return False
    found = before.get("command")
    if isinstance(found, list):
        found = found[0] if found else None
    return found == command


def skill_root() -> Path:
    """The folder of the packaged skills."""
    return Path(__file__).resolve().parent / "skills"


def _frontmatter(path: Path) -> dict[str, str]:
    """The ``key: value`` lines between the first two ``---`` lines of a SKILL.md."""
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return {}
    if not lines or lines[0].strip() != "---":
        return {}
    found: dict[str, str] = {}
    for line in lines[1:]:
        if line.strip() == "---":
            break
        key, separator, value = line.partition(":")
        if separator and not key.startswith(" "):
            found[key.strip()] = value.strip().strip("'\"")
    return found


def available_skills() -> tuple[SkillInfo, ...]:
    """The packaged skills, by id."""
    root = skill_root()
    if not root.is_dir():
        return ()
    return tuple(
        SkillInfo(path.name, _frontmatter(path / "SKILL.md").get("description", ""))
        for path in sorted(root.iterdir())
        if (path / "SKILL.md").is_file()
    )


def _ours(change: Mapping[str, Any], commands: Mapping[str, str]) -> bool:
    """True when a conflicting entry is Stackemic's own: an MCP entry that runs the same
    command, or a skill folder whose SKILL.md names the same skill."""
    resource = change["resource_id"]
    if resource in commands:
        return _runs(change.get("before"), commands[resource])
    if resource.startswith("skill:"):
        name = resource.removeprefix("skill:")
        skill = Path(change["location"]["path"]) / "SKILL.md"
        return bool(_frontmatter(skill).get("name") == name)
    return False


def _taken_over(
    changes: Sequence[Mapping[str, Any]], commands: Mapping[str, str], owned: set[str]
) -> frozenset[str]:
    """The conflicting resources whose existing entries are all Stackemic's own: entries that
    an earlier Stackemic wrote, and entries of this owner that changed after it wrote them."""
    conflicts: dict[str, list[Mapping[str, Any]]] = {}
    for change in changes:
        if change["status"] == "conflict":
            conflicts.setdefault(change["resource_id"], []).append(change)
    return frozenset(
        resource
        for resource, found in conflicts.items()
        if resource in owned or all(_ours(change, commands) for change in found)
    )


def _rows(
    changes: Sequence[Mapping[str, Any]], take_over: Sequence[str], references: Sequence[str]
) -> tuple[AgentChange, ...]:
    rows = []
    for change in changes:
        action, reason = change["status"], _plain(change["reason"] or "", references)
        if action == "conflict" and change["resource_id"] in take_over:
            action, reason = "update", "restores the Stackemic entry"
        rows.append(
            AgentChange(
                tuple(change["host_ids"]),
                change["resource_id"],
                action,
                str(Path(change["location"]["path"])),
                reason,
            )
        )
    return tuple(rows)


def _wrap(
    owner: str,
    preview: Mapping[str, Any],
    operation: Literal["apply", "remove"],
    arguments: Mapping[str, Any],
    references: tuple[str, ...] = (),
) -> AgentPlan:
    return AgentPlan(
        owner,
        _rows(preview["changes"], arguments.get("take_over", ()), references),
        tuple(preview["next_steps"]),
        operation,
        dict(arguments),
        str(preview["plan_digest"]),
        references,
    )


def _plan(
    configuration: Any,
    owner: str,
    vibe: Mapping[str, Any],
    hosts: Sequence[str],
    references: tuple[str, ...] = (),
) -> AgentPlan:
    """Plan ``vibe`` over ``hosts``, taking over Stackemic's own earlier entries."""
    if not hosts:
        return no_plan(owner)
    arguments: dict[str, Any] = {"host": list(hosts), "vibe": dict(vibe)}
    preview = configuration.plan(**arguments)
    commands = {
        f"mcp:{item['name']}": item["command"]
        for item in vibe.get("mcp", ())
        if item.get("command")
    }
    owned = set(_owned_resources(configuration, owner))
    if take_over := _taken_over(preview["changes"], commands, owned):
        arguments["take_over"] = sorted(take_over)
        preview = configuration.plan(**arguments)
    return _wrap(owner, preview, "apply", arguments, references)


def _removal(configuration: Any, owner: str) -> AgentPlan:
    arguments = {"owner": owner}
    return _wrap(owner, configuration.remove(**arguments), "remove", arguments)


def plan_servers(owner: str, servers: Sequence[Server], hosts: Sequence[str]) -> AgentPlan:
    """The change that registers ``servers`` with ``hosts`` and removes the owner's other
    entries on those hosts. An existing entry that runs the same command is taken over.
    Nothing is written."""
    vibe = {"owner": owner, "mcp": [_server(server) for server in servers]}
    references = _references(servers)
    with _unset(references), _configuration() as configuration:
        return _plan(configuration, owner, vibe, hosts, references)


def no_plan(owner: str) -> AgentPlan:
    return AgentPlan(owner, (), ())


def plan_resources(
    owner: str,
    server: Server | None,
    server_hosts: Sequence[str],
    skills: Mapping[str, Sequence[str]],
) -> AgentPlan:
    """Exactly this state for ``owner``: ``server`` on ``server_hosts`` and each skill on its
    hosts. Every other entry of the owner is removed. Nothing is written."""
    vibe: dict[str, Any] = {"owner": owner, "mcp": [], "skill": []}
    if server is not None and server_hosts:
        vibe["mcp"].append(_server(replace(server, hosts=tuple(server_hosts))))
    for skill, hosts in skills.items():
        if hosts:
            vibe["skill"].append(
                {
                    "id": skill,
                    "source": str(skill_root() / skill),
                    "install_mode": "copy",
                    "hosts": list(hosts),
                }
            )
    with _configuration() as configuration:
        owned = _owned_hosts(configuration, owner)
        if not vibe["mcp"] and not vibe["skill"]:
            return _removal(configuration, owner) if owned else no_plan(owner)
        wanted = (
            set(owned)
            | set(server_hosts if server else ())
            | {host for hosts in skills.values() for host in hosts}
        )
        span = [host for host in HOST_IDS if host in wanted]
        return _plan(configuration, owner, vibe, span)


def has_http_entries(owner: str) -> bool:
    """True when an entry of ``owner`` calls a URL. Nothing is written."""
    with _configuration() as configuration:
        changes = configuration.remove(owner=owner)["changes"]
    # Antigravity stores the URL as ``serverUrl``, each other agent as ``url``.
    return any(
        isinstance(before := change.get("before"), dict) and not _URL_KEYS.isdisjoint(before)
        for change in changes
    )


def plan_removal(owner: str) -> AgentPlan:
    """The change that removes every entry of ``owner`` from every agent. Nothing is written."""
    with _configuration() as configuration:
        return _removal(configuration, owner)


def _labels(configuration: Any) -> dict[str, str]:
    return {item["host_id"]: item["display_name"] for item in configuration.hosts()["detections"]}


def _blocked_error(blocked: Sequence[AgentChange], labels: Mapping[str, str], retry: str) -> str:
    """One sentence per blocked entry: the agent, the entry, the reason with its fix."""
    entries = "; ".join(
        f"{' and '.join(labels.get(host, host) for host in change.hosts)} {change.resource}"
        f" ({change.reason or 'blocked'})"
        for change in blocked
    )
    return f"Not written: {entries}. Fix this, then run {retry}."


def _conflict_error(conflicts: Sequence[AgentChange]) -> str:
    places = "; ".join(f"{', '.join(c.hosts)}: {c.path}" for c in conflicts)
    return (
        f"An entry named {conflicts[0].resource.removeprefix('mcp:')} that Stackemic did not "
        f"write already exists ({places}). Remove it, then run the command again."
    )


_WRITES = frozenset({"create", "update", "adopt", "remove"})


def not_written(changes: Sequence[AgentChange]) -> tuple[AgentChange, ...]:
    """The rows of an apply that wrote nothing: each planned write becomes ``failed``."""
    return tuple(replace(c, action="failed") if c.action in _WRITES else c for c in changes)


def apply(plan: AgentPlan, retry: str = "the command again") -> AgentResult:
    """Write the plan. A conflict stops the apply before any write. A blocked row is skipped
    and makes the result an error that names the agent, the entry, and the fix; ``retry`` is
    the command that writes it later. When the apply stops, setmyvibe rolls back every
    write: each planned write is ``failed`` and no agent needs a restart. setmyvibe writes
    only the plan that ``plan.digest`` names."""
    if conflicts := [c for c in plan.changes if c.action == "conflict"]:
        return AgentResult(not_written(plan.changes), (), error=_conflict_error(conflicts))
    rows, steps, log = plan.changes, plan.next_steps, None
    blocked = [change for change in rows if change.action == "blocked"]
    if not blocked and not (plan.operation and plan.writes):
        return AgentResult(rows, steps, log)
    try:
        with _unset(plan.references), _configuration() as configuration:
            if plan.operation and plan.writes:
                write = getattr(configuration, plan.operation)
                result = write(**plan.arguments, expect=plan.digest)
                take_over = plan.arguments.get("take_over", ())
                rows = _rows(result["changes"], take_over, plan.references)
                steps, log = tuple(result["next_steps"]), result["log_path"]
                blocked = [change for change in rows if change.action == "blocked"]
            labels = _labels(configuration) if blocked else {}
    except AgentConfigError as exc:
        return AgentResult(not_written(plan.changes), (), error=str(exc))
    return AgentResult(
        rows, steps, log, _blocked_error(blocked, labels, retry) if blocked else None
    )


def _owned_resources(configuration: Any, owner: str) -> dict[str, tuple[str, ...]]:
    found: dict[str, set[str]] = {}
    for row in configuration.status(owner=owner)["rows"]:
        found.setdefault(row["resource_id"], set()).update(row["host_ids"])
    return {
        resource: tuple(host for host in HOST_IDS if host in hosts)
        for resource, hosts in sorted(found.items())
    }


def _owned_hosts(configuration: Any, owner: str) -> tuple[str, ...]:
    found = {host for hosts in _owned_resources(configuration, owner).values() for host in hosts}
    return tuple(host for host in HOST_IDS if host in found)


def owned_resources(owner: str) -> dict[str, tuple[str, ...]]:
    """Each resource of ``owner`` (``mcp:<name>``, ``skill:<id>``) with its agents."""
    with _configuration() as configuration:
        return _owned_resources(configuration, owner)


def owned_hosts(owner: str) -> tuple[str, ...]:
    """The agents that have an entry of ``owner``, in setmyvibe host order."""
    with _configuration() as configuration:
        return _owned_hosts(configuration, owner)


def _rendered_entries(host: str, servers: Sequence[Server]) -> tuple[dict[str, object], Path]:
    """The part of ``host``'s configuration that holds ``servers``, and the file it belongs to.

    setmyvibe renders the entries of the agent's configuration file, so the result does not
    depend on what is installed or running.
    """
    references = _references(servers)
    try:
        with _unset(references), _configuration() as configuration:
            rendered = configuration.render(
                host=host, vibe={"owner": OWNER, "mcp": [_server(server) for server in servers]}
            )
    except AgentConfigError as exc:
        raise AgentConfigError(_plain(str(exc), references)) from exc
    document: dict[str, object] = {}
    file = Path()
    for found in rendered["entries"]:
        file = Path(str(found["location"].get("path") or ""))
        *parents, name = (str(key) for key in found["location"]["selector"])
        table: Any = document
        for key in parents:
            table = table.setdefault(key, {})
        table[name] = found["value"]
    return document, file


def entry_document(host: str, server: Server) -> dict[str, object]:
    """The part of ``host``'s configuration that holds ``server``, in that host's own shape,
    for example ``{"mcpServers": {"shop-support": {...}}}``. Writes nothing.
    """
    document, _ = _rendered_entries(host, [server])
    return document


def entries_text(host: str, servers: Sequence[Server]) -> str:
    """The entries of ``servers`` as text for the configuration file of ``host``: TOML for an
    agent that keeps TOML, such as Codex, and JSON for the others. Writes nothing.
    """
    document, file = _rendered_entries(host, servers)
    if file.suffix == ".toml":
        import tomlkit  # setmyvibe, which rendered the entries, needs it too

        text: str = tomlkit.dumps(document)
        return text.rstrip()
    return json.dumps(document, indent=2)


def entry(host: str, server: Server) -> dict[str, object]:
    """The entry that ``host`` keeps for ``server``. Writes nothing."""
    value: object = entry_document(host, server)
    while isinstance(value, dict) and len(value) == 1 and server.name not in value:
        value = next(iter(value.values()))
    found = value.get(server.name) if isinstance(value, dict) else None
    if not isinstance(found, dict):
        raise AgentConfigError(f"{host} keeps no JSON entry for MCP servers")
    return found


def developer_server(bin_dir: Path, *, windows: bool = False) -> Server:
    """The developer MCP server that setup installs, at its final path in the uv tool bin."""
    name = "stackemic-mcp.exe" if windows else "stackemic-mcp"
    return Server(DEVELOPER_SERVER, str(bin_dir / name))


__all__ = [
    "DEVELOPER_SERVER",
    "HOST_IDS",
    "INSTALL_HINT",
    "OWNER",
    "TOKEN_AS_TEXT",
    "Agent",
    "AgentChange",
    "AgentConfigError",
    "AgentPlan",
    "AgentResult",
    "AgentsUnavailable",
    "HostId",
    "Server",
    "apply",
    "available",
    "detect_agents",
    "developer_server",
    "entry",
    "entries_text",
    "entry_document",
    "owned_hosts",
    "no_plan",
    "not_written",
    "SkillInfo",
    "available_skills",
    "owned_resources",
    "owner_for",
    "plan_resources",
    "skill_root",
    "plan_removal",
    "plan_servers",
    "vscode_install",
]
