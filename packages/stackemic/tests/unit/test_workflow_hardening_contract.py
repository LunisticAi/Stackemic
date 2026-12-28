from __future__ import annotations

from pathlib import Path

import yaml


def test_workflows_enforce_coverage_floor_and_explicit_security_contracts() -> None:
    root = Path(__file__).resolve().parents[4]

    ci = (root / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    reusable = (root / ".github/workflows/reusable-validate.yml").read_text(encoding="utf-8")
    matrix = (root / ".github/workflows/matrix-tests.yml").read_text(encoding="utf-8")
    codeql = (root / ".github/workflows/codeql.yml").read_text(encoding="utf-8")
    governance = (root / ".github/workflows/dependency-governance.yml").read_text(encoding="utf-8")
    router_openapi = (root / ".github/workflows/router-openapi.yml").read_text(encoding="utf-8")
    scorecards = (root / ".github/workflows/scorecards.yml").read_text(encoding="utf-8")

    for workflow, job_name in ((reusable, "python-tests"), (matrix, "test")):
        job = yaml.safe_load(workflow)["jobs"][job_name]
        commands = "\n".join(step.get("run", "") for step in job["steps"])
        assert "tools/check_coverage_floor.py --print-pytest-args" in commands
        assert "--cov-branch" in commands
        assert '-m "not benchmark and not e2e"' in commands
        assert "packages/stackemic/tests" not in commands
        assert "python tools/check_coverage_floor.py coverage.json" in workflow
        assert "uses: actions/upload-artifact@" in workflow
    # The parts write raw data; one job combines it into the reports.
    assert "python -m coverage combine" in reusable
    assert "python -m coverage xml" in reusable
    assert "--cov-report=xml" in matrix
    assert "--cov-report=json:coverage.json" in matrix
    assert "python -m pytest" not in ci

    assert "github/codeql-action/autobuild" not in codeql
    assert "uv sync --locked" in codeql
    assert "npm ci --prefix packages/clients/typescript" in codeql
    assert "npm ci --prefix packages/apps/devtools" in codeql

    assert "uv tree --all-groups --outdated" in governance
    assert "uv export" in governance
    assert (
        "pip-audit -r build/requirements-audit.txt --skip-editable --no-deps --disable-pip"
        in governance
    )
    assert "uvx --from pip-audit" not in governance
    for package in (
        "packages/clients/typescript",
        "packages/apps/devtools",
        "packages/apps/vscode",
    ):
        assert f"npm audit --prefix {package} --audit-level=low" in governance
        assert f"npm audit --prefix {package} --omit=dev" not in governance
    assert 'npm outdated --prefix "$1"' in governance
    assert "report_outdated packages/clients/typescript" in governance
    assert "report_outdated packages/apps/devtools" in governance
    assert "report_outdated packages/apps/vscode" in governance
    assert "uses: actions/upload-artifact@" in governance
    assert "@v4" not in router_openapi
    assert "@v5" not in router_openapi
    assert "@v4" not in scorecards
    assert "@v3" not in scorecards

    assert (root / "tools/check_coverage_floor.py").exists()


THIRD_PARTY_CODE_COMMANDS = (
    "npm ci",
    "npm install",
    "npm test",
    "uv sync",
    "uv run",
    "pytest",
    "docker buildx build",
    "deploy/exercise_container_baseline.sh",
)


def _release_jobs() -> dict:
    root = Path(__file__).resolve().parents[4]
    workflow = yaml.safe_load((root / ".github/workflows/release.yml").read_text(encoding="utf-8"))
    return workflow["jobs"]


def _permission_values(permissions: object) -> list[str]:
    if isinstance(permissions, dict):
        return [str(value) for value in permissions.values()]
    if isinstance(permissions, str):
        return [permissions]
    return []


def test_release_jobs_that_run_third_party_code_have_no_write_scope() -> None:
    checked = []
    for name, job in _release_jobs().items():
        if "uses" in job:
            continue
        run_lines = [
            line
            for step in job.get("steps", [])
            for line in str(step.get("run", "")).splitlines()
            if "npm install --global" not in line
        ]
        run_text = "\n".join(run_lines)
        if not any(command in run_text for command in THIRD_PARTY_CODE_COMMANDS):
            continue
        checked.append(name)
        assert not any("write" in value for value in _permission_values(job.get("permissions"))), (
            name
        )
    assert {"materialize", "vscode-artifacts"} <= set(checked)


def test_release_checkouts_do_not_persist_credentials() -> None:
    checkouts = [
        step
        for job in _release_jobs().values()
        for step in job.get("steps", [])
        if str(step.get("uses", "")).startswith("actions/checkout@")
    ]
    assert checkouts
    for step in checkouts:
        assert step.get("with", {}).get("persist-credentials") is False, step.get(
            "name", step["uses"]
        )


def test_no_literal_smoke_tokens() -> None:
    root = Path(__file__).resolve().parents[4]
    tracked = (
        root / "Makefile",
        root / ".github/workflows/container-baseline.yml",
        root / ".github/workflows/release.yml",
    )
    for path in tracked:
        text = path.read_text(encoding="utf-8")
        assert "container-smoke-token" not in text, path.name
        assert "release-container-smoke-token" not in text, path.name
