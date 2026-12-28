from __future__ import annotations

import os
import subprocess
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[4]


def test_failed_probe_never_creates_success_evidence(tmp_path: Path) -> None:
    fake_curl = tmp_path / "curl"
    fake_curl.write_text(
        "#!/bin/sh\n"
        'while [ "$#" -gt 0 ]; do\n'
        '  if [ "$1" = "--output" ]; then shift; printf \'{"ok":true}\' > "$1"; fi\n'
        "  shift\n"
        "done\n"
        "exit 22\n",
        encoding="utf-8",
    )
    fake_curl.chmod(0o755)
    health = tmp_path / "health.json"
    ready = tmp_path / "ready.json"
    env = os.environ.copy()
    env.update(
        {
            "CURL_BIN": str(fake_curl),
            "HEALTH_OUTPUT": str(health),
            "READY_OUTPUT": str(ready),
        }
    )

    result = subprocess.run(
        ["bash", "deploy/wait_ready.sh", "http://127.0.0.1:1", "2", "0"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        env=env,
        timeout=30,
    )

    assert result.returncode == 1
    assert not health.exists()
    assert not ready.exists()


def test_successful_http_with_invalid_payload_still_fails(tmp_path: Path) -> None:
    fake_curl = tmp_path / "curl"
    fake_curl.write_text(
        "#!/bin/sh\n"
        'while [ "$#" -gt 0 ]; do\n'
        '  if [ "$1" = "--output" ]; then shift; printf \'{"ok":false}\' > "$1"; fi\n'
        "  shift\n"
        "done\n"
        "exit 0\n",
        encoding="utf-8",
    )
    fake_curl.chmod(0o755)
    env = os.environ.copy()
    env.update(
        {
            "CURL_BIN": str(fake_curl),
            "HEALTH_OUTPUT": str(tmp_path / "health.json"),
            "READY_OUTPUT": str(tmp_path / "ready.json"),
        }
    )

    result = subprocess.run(
        ["bash", "deploy/wait_ready.sh", "http://example.invalid", "1", "0"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        env=env,
        timeout=30,
    )

    assert result.returncode == 1
    assert not (tmp_path / "health.json").exists()
    assert not (tmp_path / "ready.json").exists()


def test_only_exact_http_200_payloads_publish_evidence(tmp_path: Path) -> None:
    fake_curl = tmp_path / "curl"
    fake_curl.write_text(
        "#!/bin/sh\n"
        "output=\n"
        "url=\n"
        'while [ "$#" -gt 0 ]; do\n'
        '  if [ "$1" = "--output" ]; then shift; output=$1; fi\n'
        "  url=$1\n"
        "  shift\n"
        "done\n"
        'case "$url" in\n'
        '  */health) printf \'{"status":"ok"}\' > "$output" ;;\n'
        '  */ready) printf \'{"ok":true,"code":"ok"}\' > "$output" ;;\n'
        "esac\n"
        "printf '200'\n",
        encoding="utf-8",
    )
    fake_curl.chmod(0o755)
    health = tmp_path / "health.json"
    ready = tmp_path / "ready.json"
    env = os.environ.copy()
    env.update(
        {
            "CURL_BIN": str(fake_curl),
            "HEALTH_OUTPUT": str(health),
            "READY_OUTPUT": str(ready),
        }
    )

    result = subprocess.run(
        ["bash", "deploy/wait_ready.sh", "http://example.invalid", "1", "0"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        env=env,
        timeout=30,
    )

    assert result.returncode == 0, result.stderr
    assert health.read_text(encoding="utf-8") == '{"status":"ok"}'
    assert ready.read_text(encoding="utf-8") == '{"ok":true,"code":"ok"}'


def test_evidence_move_failure_cannot_report_ready(tmp_path: Path) -> None:
    fake_curl = tmp_path / "curl"
    fake_curl.write_text(
        "#!/bin/sh\n"
        "output=\n"
        "url=\n"
        'while [ "$#" -gt 0 ]; do\n'
        '  if [ "$1" = "--output" ]; then shift; output=$1; fi\n'
        "  url=$1\n"
        "  shift\n"
        "done\n"
        'case "$url" in\n'
        '  */health) printf \'{"status":"ok"}\' > "$output" ;;\n'
        '  */ready) printf \'{"ok":true,"code":"ok"}\' > "$output" ;;\n'
        "esac\n"
        "printf '200'\n",
        encoding="utf-8",
    )
    fake_curl.chmod(0o755)
    missing = tmp_path / "missing"
    env = os.environ.copy()
    env.update(
        {
            "CURL_BIN": str(fake_curl),
            "HEALTH_OUTPUT": str(missing / "health.json"),
            "READY_OUTPUT": str(missing / "ready.json"),
        }
    )

    result = subprocess.run(
        ["bash", "deploy/wait_ready.sh", "http://example.invalid", "1", "0"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        env=env,
        timeout=30,
    )

    assert result.returncode == 1
    assert not missing.exists()


def test_container_workflow_exercises_intentional_probe_failure() -> None:
    workflow = yaml.load(
        (ROOT / ".github/workflows/container-baseline.yml").read_text(encoding="utf-8"),
        Loader=yaml.BaseLoader,
    )
    assert isinstance(workflow, dict)
    job = workflow["jobs"]["container-baseline"]
    steps = str(job["steps"])
    exercise = (ROOT / "deploy/exercise_container_baseline.sh").read_text(encoding="utf-8")
    assert "deploy/wait_ready.sh http://127.0.0.1:1 2 0" in steps
    assert "expected unreachable readiness probe to fail" in steps
    assert 'deploy/wait_ready.sh "$BASE_URL" 30 1' in exercise
    assert 'RUNTIME_TOOLS_TOKEN="$STACKEMIC_CONTAINER_SMOKE_TOKEN"' in exercise


def test_readiness_probe_sends_optional_runtime_tools_token() -> None:
    probe = (ROOT / "deploy/wait_ready.sh").read_text(encoding="utf-8")
    assert 'RUNTIME_TOOLS_TOKEN="${RUNTIME_TOOLS_TOKEN:-}"' in probe
    assert "Authorization: Bearer ${RUNTIME_TOOLS_TOKEN}" in probe
