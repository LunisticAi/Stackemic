"""The workflows name files that exist, artifacts that are unique, and tools in the right order."""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[4]
WORKFLOWS = ROOT / ".github/workflows"
TEST_PATH = re.compile(r"packages/[\w/.-]*tests[\w/.-]*")
CLIENT_BUILD = "npm run build --prefix packages/clients/typescript"


def _workflow(name: str) -> dict[str, Any]:
    text = (WORKFLOWS / name).read_text(encoding="utf-8")
    return dict(yaml.load(text, Loader=yaml.BaseLoader))


def _jobs() -> Iterator[tuple[str, dict[str, Any]]]:
    for path in sorted(WORKFLOWS.glob("*.yml")):
        for name, job in _workflow(path.name)["jobs"].items():
            yield f"{path.name}:{name}", job


def _commands(job: dict[str, Any]) -> str:
    return "\n".join(step.get("run", "") for step in job.get("steps", []))


def test_each_test_path_in_a_workflow_exists() -> None:
    named = {(name, path) for name, job in _jobs() for path in TEST_PATH.findall(_commands(job))}
    assert len(named) > 5
    assert [entry for entry in sorted(named) if not (ROOT / entry[1]).exists()] == []


def _uploads(workflow: str) -> list[str]:
    names = []
    for job in _workflow(workflow)["jobs"].values():
        for step in job.get("steps", []):
            if step.get("uses", "").startswith("actions/upload-artifact@"):
                names.append(step["with"]["name"])
        called = job.get("uses", "")
        if called.startswith("./.github/workflows/"):
            names += _uploads(Path(called).name)
    return names


def test_a_run_uploads_each_artifact_name_once() -> None:
    """A called workflow shares the artifacts of its caller, and a second upload fails."""
    for path in sorted(WORKFLOWS.glob("*.yml")):
        names = _uploads(path.name)
        assert len(names) == len(set(names)), path.name


def test_the_typescript_client_is_built_before_devtools_is_installed() -> None:
    """DevTools installs the client from its folder, and its ``prepare`` script needs the build."""
    checked = 0
    for name, job in _jobs():
        commands = _commands(job)
        install = commands.find("npm ci --prefix packages/apps/devtools")
        if install >= 0:
            checked += 1
            assert 0 <= commands.find(CLIENT_BUILD) < install, name
    assert checked


def test_each_job_that_runs_the_complete_suite_builds_the_clients_first() -> None:
    checked = 0
    for name, job in _jobs():
        commands = _commands(job)
        suite = commands.find('-m "not benchmark and not e2e"')
        if suite >= 0:
            checked += 1
            assert 0 <= commands.find(CLIENT_BUILD) < suite, name
    assert checked >= 3


def test_cargo_commands_for_the_wasm_module_run_in_its_folder() -> None:
    """Rust reads the toolchain and the target flags of the working directory."""
    folder = "packages/clients/typescript/native/iroh-wasm"
    steps = [step for _, job in _jobs() for step in job.get("steps", [])]
    assert not any(f"--manifest-path {folder}" in step.get("run", "") for step in steps)
    assert any(step.get("working-directory") == folder for step in steps)
