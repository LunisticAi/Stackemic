from __future__ import annotations

import re
from pathlib import Path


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
