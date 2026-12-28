"""Replay every plugin page's complete application and behavioral verification."""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[4]
PAGES = ROOT / ".docsdoc/templates/user/07-plugins"
PLUGIN_PAGES = (
    "01-audit",
    "02-auth",
    "03-caching",
    "04-events",
    "05-idempotency",
    "06-logging",
    "07-middleware",
    "08-ratelimit",
    "10-soft_delete",
    "11-telemetry",
    "12-timestamps",
)
pytestmark = pytest.mark.integration
_FIRST_REVISION = re.compile(r'alembic revision --autogenerate -m "initial schema"')
_APPLICATION_NAME = re.compile(r"(?m)^(\w+) = Stackemic\(")
_FILE_DATABASE = re.compile(r'SQLite\("(?!:memory:)[^"]+"\)')


def _module(source: str, name: str) -> str:
    match = re.search(rf'(?ms)^```python title="{re.escape(name)}"\n(.*?)^```$', source)
    assert match is not None, f"Missing complete {name} example"
    return match.group(1)


def _write_first_revision(
    source: str, application: str, cwd: Path, environment: dict[str, str]
) -> None:
    """Run the alembic commands of the first revision, when its app.py opens a file database."""

    if not _FILE_DATABASE.search(application):
        return
    assert _FIRST_REVISION.search(source) is not None, (
        "A page whose app.py opens a file database must name the first revision"
    )
    name = _APPLICATION_NAME.search(application)
    assert name is not None, "The app.py example must bind its Stackemic application to a name"
    for command in (
        ["-m", "stackemic.tooling.cli", "migrate", "init", "--app", f"app:{name.group(1)}"],
        ["-m", "alembic", "upgrade", "heads"],
        ["-m", "alembic", "revision", "--autogenerate", "-m", "initial schema"],
    ):
        completed = subprocess.run(
            [sys.executable, *command],
            cwd=cwd,
            env=environment,
            text=True,
            capture_output=True,
            check=False,
            timeout=60,
        )
        assert completed.returncode == 0, completed.stderr + completed.stdout


@pytest.mark.parametrize("page", PLUGIN_PAGES)
def test_plugin_page_application_and_behavior(page: str, tmp_path: Path) -> None:
    source = (PAGES / f"{page}.mdx").read_text(encoding="utf-8")
    application = _module(source, "app.py")
    verification = _module(source, "verify.py")
    assert "Stackemic(" in application
    assert "assert " in verification, "Verification must check behavior, not print readiness"
    assert "plugin_states" not in verification
    (tmp_path / "app.py").write_text(application, encoding="utf-8")
    (tmp_path / "verify.py").write_text(verification, encoding="utf-8")
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "plugin-doc-example"\nversion = "0.0.0"\n',
        encoding="utf-8",
    )
    environment = os.environ.copy()
    environment["STACKEMIC_CACHE_DIR"] = str(tmp_path / "cache")
    environment["AUTH_SECRET"] = "documentation-test-secret-not-for-production-12345"
    environment["PYTHONPATH"] = os.pathsep.join(
        [str(ROOT / "packages/stackemic/src"), environment.get("PYTHONPATH", "")]
    )
    _write_first_revision(source, application, tmp_path, environment)
    completed = subprocess.run(
        [sys.executable, "verify.py"],
        cwd=tmp_path,
        env=environment,
        text=True,
        capture_output=True,
        check=False,
        timeout=60,
    )
    assert completed.returncode == 0, completed.stderr + completed.stdout
    assert "verified" in completed.stdout


ADAPTER_PAGES = (
    "01-starlette",
    "02-fastapi",
    "05-swagger",
    "06-webmcp",
    "07-lancedb",
    "09-sqlite-vectors",
)


@pytest.mark.parametrize("page", ADAPTER_PAGES)
def test_adapter_page_verify_runs(page: str, tmp_path: Path) -> None:
    """Each adapter page's Verify section is a script that a reader can run."""
    source = (ROOT / f".docsdoc/templates/user/08-adapters/{page}.mdx").read_text(encoding="utf-8")
    verify_section = source.split("## Verify {#verify}", 1)[1].split("\n## ", 1)[0]
    assert 'title="verify.py"' in verify_section
    assert "uv run python verify.py" in verify_section
    for name in ("app.py", "webmcp.py", "verify.py"):
        if f'```python title="{name}"\n' in source:
            (tmp_path / name).write_text(_module(source, name), encoding="utf-8")
    verification = (tmp_path / "verify.py").read_text(encoding="utf-8")
    assert "assert " in verification
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "adapter-doc-example"\nversion = "0.0.0"\n',
        encoding="utf-8",
    )
    environment = os.environ.copy()
    environment["STACKEMIC_CACHE_DIR"] = str(tmp_path / "cache")
    environment["PYTHONPATH"] = os.pathsep.join(
        [str(ROOT / "packages/stackemic/src"), environment.get("PYTHONPATH", "")]
    )
    application = tmp_path / "app.py"
    if application.is_file():
        _write_first_revision(
            source, application.read_text(encoding="utf-8"), tmp_path, environment
        )
    completed = subprocess.run(
        [sys.executable, "verify.py"],
        cwd=tmp_path,
        env=environment,
        text=True,
        capture_output=True,
        check=False,
        timeout=120,
    )
    assert completed.returncode == 0, completed.stderr + completed.stdout
    assert "verified" in completed.stdout
