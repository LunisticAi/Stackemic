from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[4]


def _workflow(name: str) -> dict:
    return yaml.load(
        (ROOT / ".github/workflows" / name).read_text(encoding="utf-8"),
        Loader=yaml.BaseLoader,
    )


def test_repository_does_not_track_vscode_wheels() -> None:
    tracked = subprocess.run(
        ["git", "ls-files", "packages/apps/vscode/server/wheelhouse"],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.splitlines()

    assert tracked == []


def test_validation_packages_and_clean_installs_every_supported_vsix() -> None:
    workflow = _workflow("reusable-validate.yml")
    job = workflow["jobs"]["vscode-validation"]
    matrix = job["strategy"]["matrix"]
    steps = str(job["steps"])

    assert set(matrix["os"]) == {
        "ubuntu-24.04",
        "windows-2025",
        "macos-15-intel",
        "macos-15",
    }
    assert matrix["python-version"] == ["3.11", "3.12", "3.13", "3.14"]
    assert "npm run package:vsix" in steps
    assert "tools/verify_vscode_vsix.py" in steps
    assert "actions/upload-artifact@" in steps
    assert "vscode-vsix-${{ runner.os }}-${{ runner.arch }}-py${{ matrix.python-version }}" in steps


def test_vsix_verifier_installs_every_required_internal_package() -> None:
    source = (ROOT / "tools/verify_vscode_vsix.py").read_text(encoding="utf-8")

    assert '*[f"{name}=={version}" for name in REQUIRED_PACKAGES]' in source
    assert '"dist" / "serverLauncher.js"' in source
    assert '"launcher_started": True' in source
    assert '"launcher_reused_environment": True' in source
    assert "_start_lsp(launcher_command, temp, timeout_seconds=180)" in source
    assert "_start_lsp(launcher_command, temp)" in source


def test_vsix_verifier_starts_the_launcher_without_ensurepip() -> None:
    source = (ROOT / "tools/verify_vscode_vsix.py").read_text(encoding="utf-8")

    assert 'if "pip" not in packages:' in source
    assert '"ensurepip.py"' in source
    assert '"PYTHONPATH": str(no_ensurepip)' in source
    assert '"--prepare"' in source
    assert "_start_lsp(isolated_command, temp, env=isolated_env)" in source
    assert '"launcher_without_ensurepip": True' in source


def test_release_builds_vsix_from_exact_candidate_wheels_and_publishes_only_tested_files() -> None:
    workflow = _workflow("release.yml")
    job = workflow["jobs"]["vscode-artifacts"]
    steps = str(job["steps"])
    attest = workflow["jobs"]["attest-vscode"]
    attest_steps = str(attest["steps"])
    complete = workflow["jobs"]["complete"]
    complete_steps = str(complete["steps"])

    assert job["needs"] == ["materialize", "attest"]
    assert attest["needs"] == ["vscode-artifacts"]
    assert "Verify tested VSIX attestations" in attest_steps
    assert "attest" not in complete_steps
    assert "release-bundle/python" in steps
    assert "STACKEMIC_VSCODE_WHEEL_DIR" in steps
    assert "tools/verify_vscode_vsix.py" in steps
    assert "actions/upload-artifact@" in steps
    assert "vscode-artifacts" in complete["needs"]
    assert "actions/download-artifact@" in complete_steps
    assert "gh release upload" in complete_steps
    assert "*.vsix" in complete_steps
    assert "*.sha256" in complete_steps


def test_benchmark_result_gate_rejects_zero_and_accepts_reviewed_execution(
    tmp_path: Path,
) -> None:
    tool = ROOT / "tools/check_benchmark_results.py"
    baseline = tmp_path / "baseline.json"
    baseline.write_text(
        json.dumps({"format_version": 1, "minimum_executed_tests": 2}),
        encoding="utf-8",
    )
    junit = tmp_path / "benchmark-results.xml"
    junit.write_text(
        '<testsuites tests="2" failures="0" errors="0" skipped="0" time="1.25"/>',
        encoding="utf-8",
    )
    output = tmp_path / "summary.json"

    passed = subprocess.run(
        [
            sys.executable,
            str(tool),
            "--junit",
            str(junit),
            "--baseline",
            str(baseline),
            "--output",
            str(output),
        ],
        check=False,
        capture_output=True,
        text=True,
    )

    assert passed.returncode == 0, passed.stderr
    assert json.loads(output.read_text(encoding="utf-8"))["executed_tests"] == 2

    junit.write_text(
        '<testsuites tests="0" failures="0" errors="0" skipped="0" time="0"/>',
        encoding="utf-8",
    )
    rejected = subprocess.run(
        [
            sys.executable,
            str(tool),
            "--junit",
            str(junit),
            "--baseline",
            str(baseline),
            "--output",
            str(output),
        ],
        check=False,
        capture_output=True,
        text=True,
    )

    assert rejected.returncode != 0
    assert "benchmark_zero_execution" in rejected.stderr


def test_benchmark_workflow_runs_full_directory_and_uploads_reviewed_results() -> None:
    workflow = _workflow("benchmarks.yml")
    steps = str(workflow["jobs"]["benchmarks"]["steps"])

    assert "STACKEMIC_RUN_BENCHMARKS" in steps
    assert "python -m pytest packages/stackemic/tests/benchmarks" in steps
    assert "-m benchmark" not in steps
    assert "--junitxml=benchmark-results.xml" in steps
    assert "tools/check_benchmark_results.py" in steps
    assert "packages/stackemic/tests/benchmarks/baseline.json" in steps
    assert "actions/upload-artifact@" in steps
