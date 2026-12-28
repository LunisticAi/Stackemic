"""A Stackemic project works with the alembic command alone (README rules R1-R3).

These tests run real alembic subprocesses on a project. They fail when a later change needs a
Stackemic command to work with the schema, or a _stackemic_* table that records schema state.
"""

from __future__ import annotations

import os
import shutil
import sqlite3
import subprocess
import sys
import textwrap
from contextlib import closing
from pathlib import Path

import pytest
from stackemic.runtime.services.schema_management.project_files import write_project_files

pytestmark = [pytest.mark.integration, pytest.mark.migration_lifecycle]

APP_SOURCE = textwrap.dedent(
    """\
    from pathlib import Path

    from stackemic import BaseModel, Stack, Stackemic
    from stackemic.databases import SQLite
    from stackemic.schema import Integer, Mapped, String, mapped_column


    class Note(Stack(BaseModel)):
        __tablename__ = "note"

        id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
        title: Mapped[str] = mapped_column(String(120), nullable=False)
        # BODY COLUMN


    api = Stackemic(
        "native-project",
        stacks=[Note],
        database=SQLite("app.db"),
        project_root=Path(__file__).resolve().parent,
        mode="dev",
        schema_management={"mode": "bootstrap"},
    )
    app = api.app
    """
)
BODY_COLUMN = "body: Mapped[str | None] = mapped_column(String(200), nullable=True)"


@pytest.fixture(scope="module")
def project(tmp_path_factory: pytest.TempPathFactory) -> Path:
    root = tmp_path_factory.mktemp("native-project")
    (root / "app.py").write_text(APP_SOURCE, encoding="utf-8")
    write_project_files(root, "app:api")
    return root


def _environment() -> dict[str, str]:
    """The environment without the stackemic console script: only alembic is on the PATH."""

    environment = dict(os.environ)
    script = shutil.which("stackemic")
    if script is not None:
        directory = str(Path(script).parent)
        parts = [
            item for item in environment.get("PATH", "").split(os.pathsep) if item != directory
        ]
        environment["PATH"] = os.pathsep.join(parts)
    return environment


def _alembic(project: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "alembic", *args],
        cwd=project,
        env=_environment(),
        capture_output=True,
        text=True,
        check=False,
    )


def _output(completed: subprocess.CompletedProcess[str]) -> str:
    return completed.stdout + completed.stderr


def _revision_files(project: Path) -> list[Path]:
    return sorted((project / "migrations" / "versions").glob("*.py"))


def test_a_project_works_with_the_alembic_command_alone(project: Path) -> None:
    assert _alembic(project, "upgrade", "heads").returncode == 0

    created = _alembic(project, "revision", "--autogenerate", "-m", "initial")
    assert created.returncode == 0, _output(created)
    (first,) = _revision_files(project)
    source = first.read_text(encoding="utf-8")
    assert "op.create_table(" in source and ("'note'" in source or '"note"' in source)

    assert _alembic(project, "upgrade", "heads").returncode == 0
    assert _alembic(project, "check").returncode == 0

    (project / "app.py").write_text(
        APP_SOURCE.replace("# BODY COLUMN", BODY_COLUMN), encoding="utf-8"
    )
    changed = _alembic(project, "check")
    assert changed.returncode != 0
    assert "body" in _output(changed)

    added = _alembic(project, "revision", "--autogenerate", "-m", "add")
    assert added.returncode == 0, _output(added)
    assert len(_revision_files(project)) == 2
    assert _alembic(project, "upgrade", "heads").returncode == 0
    assert _alembic(project, "check").returncode == 0

    current = _output(_alembic(project, "current"))
    second = next(path for path in _revision_files(project) if path != first)
    for revision in ("hotswap_0001", "jobs_0002", "mesh_0006", second.name.split("_", 1)[0]):
        assert revision in current

    # A revision without --autogenerate also goes on the application history.
    manual = _alembic(project, "revision", "-m", "manual")
    assert manual.returncode == 0, _output(manual)
    (third,) = [path for path in _revision_files(project) if path not in (first, second)]
    parent = second.name.split("_", 1)[0]
    assert f"down_revision: Union[str, Sequence[str], None] = '{parent}'" in third.read_text(
        encoding="utf-8"
    )
    assert _alembic(project, "upgrade", "heads").returncode == 0


def test_alembic_version_is_the_only_version_table(project: Path) -> None:
    heads = _alembic(project, "heads")
    assert heads.returncode == 0
    printed = {line.split(" ", 1)[0] for line in heads.stdout.splitlines() if line.strip()}
    with closing(sqlite3.connect(project / "app.db")) as connection:
        tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master")}
        recorded = {row[0] for row in connection.execute("SELECT version_num FROM alembic_version")}
    assert not {name for name in tables if "_stackemic_" in name and "version" in name}
    assert "_stackemic_model_schema" not in tables
    assert recorded == printed


SHADOW_APP = textwrap.dedent(
    """\
    from pathlib import Path

    import mcp.shared.exceptions  # noqa: F401
    from stackemic import BaseModel, Stack, Stackemic
    from stackemic.databases import SQLite
    from stackemic.schema import Integer, Mapped, mapped_column


    class Thing(Stack(BaseModel)):
        __tablename__ = "thing"

        id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)


    api = Stackemic(
        "shadow-project",
        stacks=[Thing],
        database=SQLite("app.db"),
        project_root=Path(__file__).resolve().parent,
        mode="dev",
        schema_management={"mode": "bootstrap"},
    )
    app = api.app
    """
)


def test_init_of_a_package_with_a_module_named_like_an_installed_package(
    tmp_path: Path,
) -> None:
    package = tmp_path / "src" / "shadowpkg"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("", encoding="utf-8")
    (package / "mcp.py").write_text("", encoding="utf-8")
    (package / "app.py").write_text(SHADOW_APP, encoding="utf-8")
    environment = _environment()
    environment["PYTHONPATH"] = str(tmp_path / "src")

    def run(*command: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, *command],
            cwd=tmp_path,
            env=environment,
            capture_output=True,
            text=True,
            check=False,
        )

    initialised = run(
        "-c",
        "import sys; from stackemic.tooling.cli import main; "
        "sys.exit(main(['migrate', 'init', '--app', 'shadowpkg.app:api']))",
    )
    assert initialised.returncode == 0, _output(initialised)
    ini = package / "alembic.ini"
    assert "prepend_sys_path = %(here)s/.." in ini.read_text(encoding="utf-8")
    for args in (
        ("upgrade", "heads"),
        ("revision", "--autogenerate", "-m", "initial"),
        ("upgrade", "heads"),
        ("check",),
    ):
        done = run("-m", "alembic", "-c", str(ini), *args)
        assert done.returncode == 0, _output(done)
