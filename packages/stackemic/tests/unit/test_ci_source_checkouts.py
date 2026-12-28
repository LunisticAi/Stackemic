"""CI jobs get each source that the lock file reads from outside this repository."""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[4]
CLONE = "git clone --quiet --depth 1 https://github.com/LunisticAi/setmyvibe.git ../setmyvibe"
# These uv commands read the root project. `uv pip`, `uv venv`, and `uv tool` do not.
PROJECT_COMMAND = re.compile(
    r"\buv (?:sync|lock|export|tree|run)\b(?![^&;|\n]*(?:--no-project|--no-sources))"
)


# These npm scripts start Python programs of this checkout, so they need the installed project.
PYTHON_NPM_SCRIPTS = {
    "packages/clients/typescript": re.compile(r"\bnpm (?:test\b|run test:e2e)"),
    "packages/apps/devtools": re.compile(r"\bnpm run test:e2e\b"),
}


def _setmyvibe_is_a_local_source() -> bool:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    return "setmyvibe" in project["tool"]["uv"]["sources"]


def _jobs() -> dict[str, list[dict[str, str]]]:
    jobs: dict[str, list[dict[str, str]]] = {}
    for path in sorted((ROOT / ".github/workflows").glob("*.yml")):
        workflow = yaml.load(path.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
        for name, job in workflow["jobs"].items():
            jobs[f"{path.name}:{name}"] = job.get("steps", [])
    return jobs


def test_each_job_that_installs_the_project_gets_the_setmyvibe_source_first() -> None:
    """When setmyvibe comes from PyPI, the clone steps must go away with the local path."""

    needed = _setmyvibe_is_a_local_source()
    installs = 0
    for name, steps in _jobs().items():
        commands = [step.get("run", "") for step in steps]
        clones = [index for index, command in enumerate(commands) if command.strip() == CLONE]
        uses = [index for index, command in enumerate(commands) if PROJECT_COMMAND.search(command)]
        installs += bool(uses)
        assert len(clones) == (1 if uses and needed else 0), name
        if clones:
            checkout = next(
                index
                for index, step in enumerate(steps)
                if step.get("uses", "").startswith("actions/checkout@")
            )
            assert checkout < clones[0] < uses[0], name
    assert installs > 10


def test_each_job_that_starts_python_through_npm_installs_the_project_first() -> None:
    checked = 0
    for name, steps in _jobs().items():
        installed = False
        for step in steps:
            command = step.get("run", "")
            installed = installed or "uv sync" in command
            script = PYTHON_NPM_SCRIPTS.get(step.get("working-directory", ""))
            if script is not None and script.search(command):
                checked += 1
                assert installed, f"{name}: {command.strip()}"
    assert checked >= 5


def test_a_project_command_is_found_next_to_a_command_without_the_project() -> None:
    assert PROJECT_COMMAND.search("uv sync --locked && uv run --no-project python x")
    assert not PROJECT_COMMAND.search("uv run --no-project python x")
    assert not PROJECT_COMMAND.search("uv pip install ./packages/stackemic")


def test_the_contributor_setup_gets_the_setmyvibe_source() -> None:
    setup = (ROOT / "CONTRIBUTING.md").read_text(encoding="utf-8").split("uv sync")[0]

    assert (
        "git clone https://github.com/LunisticAi/setmyvibe.git" in setup
    ) == _setmyvibe_is_a_local_source()


def test_ci_checks_generated_documentation_only_when_docsdoc_can_be_installed() -> None:
    """Docsdoc is private: a public runner cannot install it. The other checks always run."""

    path = ROOT / ".github/workflows/reusable-validate.yml"
    jobs = yaml.load(path.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)["jobs"]
    documentation = "\n".join(
        step.get("run", "") for step in jobs["documentation-validation"]["steps"]
    )
    generated = "\n".join(step.get("run", "") for step in jobs["docsdoc-validation"]["steps"])

    assert "docsdoc" not in documentation
    assert "tools/check_documentation.py" in documentation
    assert "tools/check_docs_topology.py --all" in documentation
    assert "if" not in jobs["documentation-validation"]
    assert jobs["docsdoc-validation"]["if"] == "${{ vars.DOCSDOC_VALIDATION == 'true' }}"
    assert "make docsdoc-bootstrap" in generated
    assert "tools/check_docsdoc_sync.py" in generated
