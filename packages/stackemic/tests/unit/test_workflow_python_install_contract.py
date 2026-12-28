from __future__ import annotations

import json
import re
import tomllib
from pathlib import Path

import yaml


def test_workflows_use_locked_uv_install_path() -> None:
    repo_root = Path(__file__).resolve().parents[4]
    lockfile = repo_root / "uv.lock"
    lock_text = lockfile.read_text(encoding="utf-8")

    for needle in [
        'name = "pyjwt"',
        'name = "build"',
        'name = "twine"',
        'name = "pytest-asyncio"',
        'name = "psutil"',
        'name = "circuitbreaker"',
        'name = "stackemic-auth"',
    ]:
        assert needle in lock_text, f"expected {needle} in uv.lock"

    ci_content = (repo_root / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    assert "uv sync --locked --extra dev --extra all" in ci_content
    release_content = (repo_root / ".github/workflows/release.yml").read_text(encoding="utf-8")
    assert "uses: ./.github/workflows/reusable-validate.yml" in release_content

    for path in [
        repo_root / ".github/workflows/matrix-tests.yml",
        repo_root / ".github/workflows/release.yml",
        repo_root / ".github/workflows/router-openapi.yml",
    ]:
        content = path.read_text(encoding="utf-8")
        assert re.search(r"uv sync --locked .*--extra all", content)
        assert "--extra auth" not in content
        assert "--extra telemetry" not in content
        assert "--extra server" not in content
        assert "pip install -e" not in content
        assert "pip install --upgrade pip build" not in content


def test_each_uv_job_names_its_python() -> None:
    """Without ``UV_PYTHON``, uv follows ``.python-version`` and not the Python of the job."""

    repo_root = Path(__file__).resolve().parents[4]
    checked = 0
    for path in sorted((repo_root / ".github/workflows").glob("*.yml")):
        jobs = yaml.safe_load(path.read_text(encoding="utf-8"))["jobs"]
        for name, job in jobs.items():
            steps = job.get("steps", [])
            commands = "\n".join(step.get("run", "") for step in steps)
            if not re.search(r"\buv (sync|venv|run|pip|build|lock|export)\b", commands):
                continue
            [version] = {
                step["with"]["python-version"]
                for step in steps
                if step.get("uses", "").startswith("actions/setup-python@")
            }
            expected = "3.14t" if name == "free-threaded-validation" else version
            assert job.get("env", {}).get("UV_PYTHON") == expected, f"{path.name}: {name}"
            checked += 1
    assert checked >= 20


def test_a_checkout_on_windows_keeps_unix_line_endings() -> None:
    repo_root = Path(__file__).resolve().parents[4]
    lines = (repo_root / ".gitattributes").read_text(encoding="utf-8").splitlines()
    assert "* text=auto eol=lf" in lines


def test_every_public_package_names_the_same_author() -> None:
    repo_root = Path(__file__).resolve().parents[4]
    packages = repo_root / "packages"
    found = 0
    for path in packages.rglob("pyproject.toml"):
        project = tomllib.loads(path.read_text(encoding="utf-8")).get("project", {})
        if "authors" in project:
            assert project["authors"] == [{"name": "Lunistic Labs"}], path
            found += 1
    for path in packages.rglob("package.json"):
        if "node_modules" in path.parts:
            continue
        author = json.loads(path.read_text(encoding="utf-8")).get("author")
        assert author in (None, "Lunistic Labs"), path
    assert found >= 31
