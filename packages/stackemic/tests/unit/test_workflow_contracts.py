from __future__ import annotations

import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[4]
PERMISSION_LEVELS = {"none": 0, "read": 1, "write": 2}


def _load_workflow(path: Path) -> dict:
    data = yaml.load(path.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
    assert isinstance(data, dict)
    return data


def test_container_baseline_workflow_and_release_gates() -> None:
    root = Path(__file__).resolve().parents[4]

    container = _load_workflow(root / ".github/workflows/container-baseline.yml")
    ci = _load_workflow(root / ".github/workflows/ci.yml")
    matrix = _load_workflow(root / ".github/workflows/matrix-tests.yml")
    release = _load_workflow(root / ".github/workflows/release.yml")

    assert isinstance(container.get("on"), dict)
    assert "workflow_call" in container["on"]
    baseline_job = container["jobs"]["container-baseline"]
    baseline_steps = str(baseline_job["steps"])
    exercise_script = (root / "deploy/exercise_container_baseline.sh").read_text(encoding="utf-8")
    assert "docker compose -f deploy/docker-compose.yml build" in baseline_steps
    assert 'deploy/wait_ready.sh "$BASE_URL" 30 1' in exercise_script
    assert "docker compose -f deploy/docker-compose.yml down" in baseline_steps
    assert "deploy/exercise_container_baseline.sh" in baseline_steps
    assert "backup_sqlite.py" in exercise_script
    assert "restore_sqlite.py" in exercise_script

    assert "container-baseline" not in ci["jobs"]
    assert "push" in ci["on"] and "pull_request" in ci["on"]
    assert "workflow_dispatch" in matrix["on"]
    assert "push" not in matrix["on"]
    assert "pull_request" not in matrix["on"]

    assert (
        release["jobs"]["container-baseline"]["uses"]
        == "./.github/workflows/container-baseline.yml"
    )
    assert set(release["jobs"]["materialize"]["needs"]) == {
        "reservation",
        "validate",
        "container-baseline",
        "codeql",
        "secret-scanning",
        "dependency-governance",
        "warnings",
        "scorecards",
    }
    assert release["jobs"]["smoke-python"]["needs"] == ["materialize", "attest"]
    assert release["jobs"]["smoke-sdist"]["needs"] == ["materialize", "attest"]
    assert release["jobs"]["smoke-npm"]["needs"] == ["materialize", "attest"]
    assert set(release["jobs"]["release-gate"]["needs"]) == {
        "smoke-python",
        "smoke-sdist",
        "smoke-npm",
        "vscode-artifacts",
        "attest",
        "attest-vscode",
        "container-publish",
    }
    assert release["jobs"]["publish-foundation"]["needs"] == ["release-gate"]


def test_workflows_define_permissions() -> None:
    root = Path(__file__).resolve().parents[4]
    workflow_paths = [
        ".github/workflows/ci.yml",
        ".github/workflows/matrix-tests.yml",
        ".github/workflows/reusable-validate.yml",
        ".github/workflows/warnings.yml",
        ".github/workflows/benchmarks.yml",
        ".github/workflows/router-openapi.yml",
        ".github/workflows/dependency-governance.yml",
    ]
    for relative_path in workflow_paths:
        workflow = _load_workflow(root / relative_path)
        permissions = workflow.get("permissions")
        assert isinstance(permissions, dict), f"missing permissions block: {relative_path}"
        assert permissions.get("contents") == "read", f"contents: read required: {relative_path}"


def test_reusable_validation_covers_minimum_and_latest_fastmcp() -> None:
    root = Path(__file__).resolve().parents[4]
    workflow_path = root / ".github/workflows/reusable-validate.yml"
    workflow = _load_workflow(workflow_path)
    job = workflow["jobs"]["fastmcp-compatibility"]
    combinations = job["strategy"]["matrix"]["include"]

    assert combinations == [
        {
            "lane": "minimum",
            "python-version": "3.11",
            "fastmcp-spec": "fastmcp==4.1.8",
        },
        {
            "lane": "latest",
            "python-version": "3.14",
            "fastmcp-spec": "fastmcp>=4.1.8,<5",
        },
    ]

    rendered_steps = str(job["steps"])
    assert 'uv sync --extra dev --extra all --upgrade-package "$FASTMCP_SPEC"' in rendered_steps
    assert "uv pip check" in rendered_steps
    assert (
        '-k "fastmcp or installed_mcp_private_bridge or application_runtime_singleton"'
        in rendered_steps
    )

    windows_steps = str(workflow["jobs"]["windows-runtime-validation"]["steps"])
    assert (
        "test_installed_mcp_private_bridge.py::"
        "test_installed_subprocess_sqlite_write_session_state_and_result_completion"
        in windows_steps
    )


def test_each_action_has_one_pin_with_a_version_comment() -> None:
    pins: dict[str, set[str]] = {}
    for path in sorted((ROOT / ".github").rglob("*.yml")):
        for line in path.read_text(encoding="utf-8").splitlines():
            match = re.match(r"\s*(?:- )?uses: (?!\./)(.+)$", line)
            if match is None:
                continue
            pin = re.fullmatch(r"([^@\s]+)@([0-9a-f]{40}) # v\d+(?:\.\d+)*", match[1])
            assert pin is not None, f"{path.name}: {line.strip()}"
            pins.setdefault(pin[1], set()).add(pin[2])

    assert pins
    assert {action: refs for action, refs in pins.items() if len(refs) > 1} == {}


def test_called_workflows_ask_for_no_more_than_their_caller_grants() -> None:
    excesses = []
    calls = 0
    for path in sorted((ROOT / ".github/workflows").glob("*.yml")):
        caller = _load_workflow(path)
        for job_name, job in caller["jobs"].items():
            target = job.get("uses", "")
            if not target.startswith("./.github/workflows/"):
                continue
            calls += 1
            grant = job.get("permissions", caller.get("permissions", {}))
            called = _load_workflow(ROOT / target)
            for block in (called, *called["jobs"].values()):
                excesses += [
                    f"{path.name}:{job_name} -> {target}: {scope}: {level}"
                    for scope, level in block.get("permissions", {}).items()
                    if PERMISSION_LEVELS[level] > PERMISSION_LEVELS[grant.get(scope, "none")]
                ]

    assert calls
    assert excesses == []
