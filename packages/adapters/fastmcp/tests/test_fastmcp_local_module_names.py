"""A project file named mcp.py must not hide the installed MCP SDK."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

APP = """
from stackemic import GET, BaseModel, Stack, Stackemic
from stackemic.adapters.fastmcp import FastMCPAdapter
from stackemic.databases import SQLite
from stackemic.schema import Mapped, String, mapped_column


class Item(Stack(BaseModel)):
    __tablename__ = "items"
    title: Mapped[str] = mapped_column(String(80), nullable=False)

    @GET(auth=False)
    def count(self):
        return 0


api = Stackemic(
    "shop", stacks=[Item], database=SQLite("app.db"), adapters=[FastMCPAdapter()], mode="dev"
)
"""
MCP = "from app import api\n\nmcp = api.fastmcp.server()\n"


def _run(folder: Path, *command: str) -> subprocess.CompletedProcess[str]:
    environment = {**os.environ, "STACKEMIC_CACHE_DIR": str(folder / "cache")}
    return subprocess.run(
        [sys.executable, *command],
        cwd=folder,
        env=environment,
        capture_output=True,
        text=True,
        timeout=90,
        check=False,
    )


@pytest.fixture
def project(tmp_path: Path) -> Path:
    (tmp_path / "app.py").write_text(APP, encoding="utf-8")
    (tmp_path / "mcp.py").write_text(MCP, encoding="utf-8")
    return tmp_path


def test_a_script_in_the_project_folder_imports_the_application(project: Path) -> None:
    (project / "call.py").write_text(
        "import sys\n"
        "before = list(sys.path)\n"
        "from app import api\n"
        "import mcp\n"
        "assert sys.path == before\n"
        "print(api.name, hasattr(mcp, '__path__'))\n",
        encoding="utf-8",
    )

    result = _run(project, "call.py")

    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines()[-1] == "shop True"


def test_the_mcp_export_of_the_project_still_loads(project: Path) -> None:
    (project / "load.py").write_text(
        "import importlib.util\n"
        "from app import api\n"
        "spec = importlib.util.spec_from_file_location('project_mcp', 'mcp.py')\n"
        "module = importlib.util.module_from_spec(spec)\n"
        "spec.loader.exec_module(module)\n"
        "print(type(module.mcp).__name__)\n",
        encoding="utf-8",
    )

    result = _run(project, "load.py")

    assert result.returncode == 0, result.stderr


def test_the_alembic_command_runs_next_to_a_project_mcp_file(project: Path) -> None:
    from stackemic.runtime.services.schema_management.project_files import scaffold_files

    for name, content in scaffold_files("app:api").items():
        (project / name).parent.mkdir(parents=True, exist_ok=True)
        (project / name).write_text(content, encoding="utf-8")

    upgraded = _run(project, "-m", "alembic", "upgrade", "heads")
    assert upgraded.returncode == 0, upgraded.stderr
    revision = _run(project, "-m", "alembic", "revision", "--autogenerate", "-m", "first")

    assert revision.returncode == 0, revision.stderr
    assert len(list((project / "migrations/versions").glob("*.py"))) == 1
