from __future__ import annotations

import re
import tomllib
import warnings
from pathlib import Path

import pytest
import yaml


def test_python_test_tree_contract_is_stackemic_only() -> None:
    repo_root = Path(__file__).resolve().parents[4]
    legacy_tests = repo_root / "tests"
    assert not legacy_tests.exists()

    testpaths: list[str] = []
    in_testpaths = False
    for line in (repo_root / "pyproject.toml").read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not in_testpaths:
            if stripped.startswith("testpaths"):
                in_testpaths = True
                payload = stripped.split("=", 1)[1].strip()
                if payload.startswith("["):
                    start = payload.lstrip("[")
                    entries = start
                else:
                    continue
            else:
                continue
        else:
            entries = line.strip()
        if "]" in entries:
            prefix, _sep, _rest = entries.partition("]")
            values = (prefix + "]") if in_testpaths else entries
            for value in re.findall(r"\"([^\"]+)\"", values):
                testpaths.append(value)
            in_testpaths = False
        else:
            for value in re.findall(r"\"([^\"]+)\"", entries):
                testpaths.append(value)

    assert testpaths == [
        "packages/stackemic/tests",
        "packages/adapters/starlette/tests",
        "packages/adapters/fastapi/tests",
        "packages/adapters/cli/tests",
        "packages/adapters/fastmcp/tests",
        "packages/adapters/swagger/tests",
        "packages/orbits/commands/tests",
        "packages/orbits/files/tests",
        "packages/orbits/git/tests",
        "packages/orbits/projects/tests",
        "packages/plugins/auth/tests",
        "packages/plugins/caching/tests",
        "packages/plugins/idempotency/tests",
        "packages/plugins/push/tests",
        "packages/push-relay/tests",
        "packages/plugins/telemetry/tests",
        "packages/adapters/iroh/tests",
        "packages/adapters/lancedb/tests",
        "packages/adapters/sqlite_vectors/tests",
        "packages/adapters/webmcp/tests",
        "packages/tooling/language-server/tests",
        "packages/tooling/mcp-server/tests",
    ]

    source_of_truth = (repo_root / "docs/developer/01-architecture/01-overview.md").read_text(
        encoding="utf-8"
    )
    for token in re.findall(r"`([^`]*)`", source_of_truth):
        if token.startswith("tests/") or token.startswith("/tests/"):
            raise AssertionError(f"found legacy test path token in source-of-truth: {token!r}")
    for path in re.findall(r"\]\(([^)]+)\)", source_of_truth):
        token = path.split(" ", 1)[0]
        if token.startswith("tests/") or token.startswith("/tests/"):
            raise AssertionError(f"found legacy linked test path in source-of-truth: {token!r}")


def test_python_testpaths_cover_every_workspace_package_suite() -> None:
    repo_root = Path(__file__).resolve().parents[4]
    pyproject = tomllib.loads((repo_root / "pyproject.toml").read_text(encoding="utf-8"))

    configured = set(pyproject["tool"]["pytest"]["ini_options"]["testpaths"])
    expected = {
        f"{member}/tests"
        for member in pyproject["tool"]["uv"]["workspace"]["members"]
        if (repo_root / member / "tests").is_dir()
    }

    assert configured == expected


def test_python_workflows_use_root_collection_and_repo_pythonpath() -> None:
    repo_root = Path(__file__).resolve().parents[4]

    for filename, job_name in (
        ("reusable-validate.yml", "python-tests"),
        ("matrix-tests.yml", "test"),
    ):
        workflow = (repo_root / ".github" / "workflows" / filename).read_text(encoding="utf-8")
        job = yaml.safe_load(workflow)["jobs"][job_name]
        assert job["env"]["PYTHONPATH"] == "${{ github.workspace }}"
        commands = "\n".join(step.get("run", "") for step in job["steps"])
        assert "python -m pytest" in commands
        assert "packages/stackemic/tests" not in commands

    ci = (repo_root / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    assert "python -m pytest" not in ci


def test_every_warning_fails_a_test(pytestconfig: pytest.Config) -> None:
    filters = pytestconfig.getini("filterwarnings")
    assert filters[0] == "error"
    for accepted in filters[1:]:
        action, message, category = accepted.split(":")[:3]
        assert action == "ignore" and message and category, accepted

    with pytest.raises(UserWarning, match="planted"):
        warnings.warn("planted", UserWarning, stacklevel=1)
