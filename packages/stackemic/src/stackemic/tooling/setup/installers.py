"""Install, upgrade, remove, restore, and verify setup components."""

from __future__ import annotations

import hashlib
import re
import shutil
import tomllib
from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import TextIO

from .components import (
    BASE_DISTRIBUTION,
    CLI,
    CLI_DISTRIBUTION,
    DEVTOOLS,
    DEVTOOLS_PACKAGE,
    LSP,
    MCP,
    VSCODE_EXTENSION,
    Environment,
    component,
    vscode_storage_dir,
)
from .plan import Action, Plan, Step, Unavailable, remove_command
from .probe import Probe

RELEASE_DOWNLOAD_URL = "https://github.com/LunisticAi/Stackemic/releases/download"
_DEVTOOLS_ENTRY = Path("dist/server/cli.js")
_SOURCE_VSIX = Path("packages/apps/vscode/dist/stackemic-vscode.vsix")
_SOURCE_DEVTOOLS = Path("packages/apps/devtools")


class Outcome(str, Enum):
    DONE = "done"
    KEPT = "kept"
    SKIPPED = "skipped"
    BLOCKED = "blocked"
    FAILED = "failed"


@dataclass(frozen=True)
class Sources:
    """Where artifacts come from. Without overrides, setup uses the public release."""

    checkout: Path | None = None
    vsix: Path | None = None
    wheelhouse: Path | None = None


@dataclass(frozen=True)
class StepResult:
    component: str
    outcome: Outcome
    detail: str = ""


@dataclass
class Context:
    probe: Probe
    sources: Sources
    target: str
    cache_dir: Path
    log: TextIO
    server_python: str | None = None


def vsix_asset_name(version: str, system: str, machine: str, python: str) -> str:
    return f"stackemic-vscode-{version}-{system}-{machine}-py{python}.vsix"


def unavailable_artifacts(sources: Sources) -> dict[str, Unavailable]:
    """Return components whose local artifact is missing in checkout mode."""
    missing: dict[str, Unavailable] = {}
    if sources.checkout is None:
        return missing
    devtools = sources.checkout / _SOURCE_DEVTOOLS
    if not (devtools / _DEVTOOLS_ENTRY).is_file():
        missing[DEVTOOLS] = Unavailable(
            f"the checkout has no DevTools build ({devtools / _DEVTOOLS_ENTRY})",
            f"Run: npm --prefix {devtools} ci && npm --prefix {devtools} run build",
        )
    if sources.vsix is None and not (sources.checkout / _SOURCE_VSIX).is_file():
        vscode = sources.checkout / "packages/apps/vscode"
        missing[VSCODE_EXTENSION] = Unavailable(
            "the checkout has no packaged VSIX",
            f"Run: npm --prefix {vscode} ci && npm --prefix {vscode} run package:vsix, "
            "or pass --vsix PATH",
        )
    return missing


def _find_links(context: Context) -> list[str]:
    """Install from the wheelhouse of a checkout. A checkout build keeps its version number,
    so uv's cache can hold an older wheel of the same name and version: every distribution of
    the wheelhouse is installed again from its new wheel."""
    wheelhouse = context.sources.wheelhouse
    if wheelhouse is None:
        return []
    names = sorted(
        {
            re.sub(r"[-_.]+", "-", path.name.split("-", 1)[0]).lower()
            for path in wheelhouse.glob("*.whl")
        }
    )
    refresh = [part for name in names for part in ("--reinstall-package", name)]
    return ["--find-links", str(wheelhouse), *refresh]


def uv_install_command(step: Step, context: Context) -> list[str]:
    """Return the ``uv tool install`` command of a uv-owned component."""
    version = context.target
    if step.component == CLI:
        command = [
            "uv",
            "tool",
            "install",
            f"{CLI_DISTRIBUTION}[setup]=={version}",
            "--with",
            f"{BASE_DISTRIBUTION}=={version}",
        ]
    else:
        command = ["uv", "tool", "install", f"{component(step.component).uv_tool}=={version}"]
    return [*command, *_find_links(context)]


def devtools_install_command(context: Context) -> list[str]:
    if context.sources.checkout is not None:
        return ["npm", "install", "--global", str(context.sources.checkout / _SOURCE_DEVTOOLS)]
    return ["npm", "install", "--global", f"{DEVTOOLS_PACKAGE}@{context.target}"]


def _path_sources(checkout: Path) -> dict[str, Path]:
    """The ``[tool.uv.sources]`` entries of the checkout that point to a local folder."""
    try:
        project = tomllib.loads((checkout / "pyproject.toml").read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError):
        return {}
    sources = project.get("tool", {}).get("uv", {}).get("sources", {})
    return {
        name: (checkout / str(spec["path"])).resolve()
        for name, spec in sources.items()
        if isinstance(spec, dict) and "path" in spec
    }


def build_wheelhouse(context: Context) -> StepResult | None:
    """Build every workspace wheel of the checkout, and the wheel of every dependency that the
    checkout takes from a local folder: no registry has those. Return a failure, or ``None``."""
    checkout = context.sources.checkout
    wheelhouse = context.sources.wheelhouse
    if checkout is None or wheelhouse is None:
        return None
    wheelhouse.mkdir(parents=True, exist_ok=True)
    builds = [["uv", "build", "--all-packages", "--wheel", "--out-dir", str(wheelhouse)]]
    for name, folder in _path_sources(checkout).items():
        if not folder.is_dir():
            detail = f"the path source {name} of {checkout} is missing: {folder}"
            return StepResult(CLI, Outcome.FAILED, detail)
        builds.append(["uv", "build", str(folder), "--wheel", "--out-dir", str(wheelhouse)])
    for argv in builds:
        result = context.probe.run(argv, cwd=checkout, log=context.log)
        if not result.ok:
            detail = f"uv build failed in {checkout}: {result.text[-300:]}"
            return StepResult(CLI, Outcome.FAILED, detail)
    return None


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _expected_digest(text: str) -> str:
    return text.strip().split()[0].lower() if text.strip() else ""


def resolve_vsix(context: Context, version: str | None = None) -> Path:
    """Return a verified VSIX path. Raise ``ValueError`` with the reason on failure.

    ``version`` selects a release VSIX other than the target, for a restore.
    """
    sources = context.sources
    release = version or context.target
    if version is None and sources.vsix is not None:
        candidate = sources.vsix
    elif version is None and sources.checkout is not None:
        candidate = sources.checkout / _SOURCE_VSIX
    else:
        if context.server_python is None:
            raise ValueError("no Python 3.11 to 3.14 for the extension server")
        name = vsix_asset_name(
            release, context.probe.system, context.probe.machine, context.server_python
        )
        url = f"{RELEASE_DOWNLOAD_URL}/v{release}/{name}"
        candidate = context.cache_dir / "vsix" / name
        digest_file = candidate.with_name(f"{name}.sha256")
        try:
            context.probe.download(url, candidate)
            context.probe.download(f"{url}.sha256", digest_file)
        except OSError as exc:
            raise ValueError(f"cannot download {url}: {exc}") from exc
    if not candidate.is_file():
        raise ValueError(f"VSIX not found: {candidate}")
    digest_file = candidate.with_name(f"{candidate.name}.sha256")
    if digest_file.is_file():
        expected = _expected_digest(digest_file.read_text(encoding="utf-8"))
        if expected != _sha256(candidate):
            raise ValueError(f"SHA-256 digest mismatch for {candidate}")
    elif version is not None or (sources.vsix is None and sources.checkout is None):
        raise ValueError(f"missing SHA-256 digest for {candidate}")
    return candidate


def _run(context: Context, step: Step, command: list[str]) -> StepResult:
    result = context.probe.run(command, log=context.log)
    if result.ok:
        return StepResult(step.component, Outcome.DONE)
    return StepResult(
        step.component,
        Outcome.FAILED,
        f"command failed ({result.returncode}): {' '.join(command)}",
    )


def _remove_storage(step: Step, context: Context, result: StepResult) -> StepResult:
    """Delete the extension storage folder when it did not exist before setup."""
    if result.outcome is not Outcome.DONE or step.before is None or step.before.storage:
        return result
    storage = vscode_storage_dir(context.probe.system)
    try:
        if storage.exists():
            shutil.rmtree(storage)
    except OSError as exc:
        return StepResult(step.component, Outcome.FAILED, f"cannot remove {storage}: {exc}")
    return result


def _restore_step(step: Step, context: Context) -> StepResult:
    if step.before is None or step.before.version is None:
        return StepResult(step.component, Outcome.FAILED, "no recorded version to restore")
    if step.component != VSCODE_EXTENSION:
        return _run(context, step, list(step.before.restore))
    try:
        vsix = resolve_vsix(context, step.before.version)
    except ValueError as exc:
        return StepResult(step.component, Outcome.FAILED, str(exc))
    return _run(context, step, ["code", "--install-extension", str(vsix), "--force"])


def run_step(step: Step, context: Context) -> StepResult:
    """Run one runnable step."""
    if step.action is Action.REMOVE:
        result = _run(context, step, remove_command(step.component))
    elif step.action is Action.RESTORE:
        result = _restore_step(step, context)
    else:
        return install_step(step, context)
    if step.component == VSCODE_EXTENSION:
        return _remove_storage(step, context, result)
    return result


def install_step(step: Step, context: Context) -> StepResult:
    """Install or upgrade one component to the target release."""
    if step.component in {CLI, MCP, LSP}:
        return _run(context, step, uv_install_command(step, context))
    if step.component == DEVTOOLS:
        return _run(context, step, devtools_install_command(context))
    try:
        vsix = resolve_vsix(context)
    except ValueError as exc:
        return StepResult(step.component, Outcome.FAILED, str(exc))
    return _run(context, step, ["code", "--install-extension", str(vsix), "--force"])


def verify(step: Step, environment: Environment) -> StepResult:
    """Compare a finished step with a fresh detection."""
    found = environment.installed.get(step.component)
    if step.action is Action.REMOVE:
        if found is not None:
            return StepResult(step.component, Outcome.FAILED, "still installed after removal")
        return StepResult(step.component, Outcome.DONE)
    if found is None:
        return StepResult(step.component, Outcome.FAILED, "not found after installation")
    if found.version != step.target:
        return StepResult(
            step.component,
            Outcome.FAILED,
            f"version {found.version} found after installation, {step.target} expected",
        )
    if step.component == CLI and (
        set(found.adapters) != set(step.adapters) or set(found.plugins) != set(step.plugins)
    ):
        return StepResult(
            step.component, Outcome.FAILED, "adapters or plugins differ after installation"
        )
    return StepResult(step.component, Outcome.DONE)


def execute(
    plan: Plan,
    context: Context,
    redetect: Callable[[], Environment],
    on_step: Callable[[Step], None] | None = None,
    on_result: Callable[[StepResult], None] | None = None,
) -> list[StepResult]:
    """Run every runnable step, then verify them against a fresh detection."""
    results: dict[str, StepResult] = {}
    if plan.runnable and (failure := build_wheelhouse(context)):
        for step in plan.runnable:
            results[step.component] = StepResult(step.component, Outcome.FAILED, failure.detail)
    for step in plan.runnable:
        if step.component in results:
            continue
        if on_step:
            on_step(step)
        results[step.component] = run_step(step, context)
        if on_result:
            on_result(results[step.component])
    if any(result.outcome is Outcome.DONE for result in results.values()):
        fresh = redetect()
        for step in plan.runnable:
            if results[step.component].outcome is Outcome.DONE:
                results[step.component] = verify(step, fresh)
    ordered: list[StepResult] = []
    for step in plan.steps:
        if step.component in results:
            ordered.append(results[step.component])
        elif step.action is Action.KEEP:
            ordered.append(StepResult(step.component, Outcome.KEPT, step.reason))
        elif step.action is Action.BLOCKED:
            ordered.append(StepResult(step.component, Outcome.BLOCKED, step.reason))
        else:
            ordered.append(StepResult(step.component, Outcome.SKIPPED, step.reason))
    return ordered


__all__ = [
    "RELEASE_DOWNLOAD_URL",
    "Context",
    "Outcome",
    "Sources",
    "StepResult",
    "build_wheelhouse",
    "devtools_install_command",
    "execute",
    "install_step",
    "resolve_vsix",
    "run_step",
    "unavailable_artifacts",
    "uv_install_command",
    "verify",
    "vsix_asset_name",
]
