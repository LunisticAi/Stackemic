"""Continuous tracker-tutorial replay: one project, one evolving database.

Drives the chapter checkpoints of the MCP + CLI project-tracker tutorial in
order against the real public surfaces — HTTP through ``LifespanTestClient``,
the CLI through a real ``python -m cli`` subprocess, and MCP through the real
FastMCP in-process client. All eight chapters replay end to end on one evolving
``tracker.db``; the Comment constellation chapter relies on dev bootstrap
discovering composed constellations as persisted models (covered by the
focused regression tests at the bottom of this module and the unit tests in
``test_schema_bootstrap.py``).
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[4]
pytestmark = pytest.mark.integration


# ---------------------------------------------------------------------------
# Complete-file chapter states (flat project layout, exactly as the reader
# builds them). One file per stage overwrite; chapter 5 is the blocked stage.
# ---------------------------------------------------------------------------

APP_CH1 = """
from __future__ import annotations

from stackemic import BaseModel, POST, Session, Stack, Stackemic
from stackemic.databases import SQLite
from stackemic.errors import NotFoundError
from stackemic.schema import Boolean, Integer, Mapped, String, mapped_column


class Task(Stack(BaseModel)):
    __tablename__ = "tasks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    done: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    def post(self, title) -> Task:
        row = Task(title=title)
        Session.add(row)
        Session.commit()
        return row

    def get(self, done: bool | None = None) -> list[Task]:
        query = Session.query(Task).order_by(Task.id)
        if done is not None:
            query = query.filter(Task.done == done)
        return query.all()

    @POST("complete")
    def complete(self, id) -> Task:
        row = Session.get(Task, id)
        if row is None:
            raise NotFoundError(f"task {id} does not exist")
        row.done = True
        Session.commit()
        return row


api = Stackemic(
    "tracker",
    stacks=[Task],
    database=SQLite("tracker.db"),
    prefix="/api",
    mode="dev",
    schema_management={"mode": "bootstrap"},
    policy_defaults={"auth": {"enabled": False, "required": False}},
)

app = api.app
"""

APP_CH2 = """
from __future__ import annotations

from stackemic import BaseModel, GET, POST, Session, Stack, Stackemic
from stackemic.adapters.cli import TyperAdapter
from stackemic.adapters.starlette import StarletteAdapter
from stackemic.databases import SQLite
from stackemic.errors import NotFoundError
from stackemic.schema import Boolean, Integer, Mapped, String, mapped_column


class Task(Stack(BaseModel)):
    __tablename__ = "tasks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    done: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    @POST("")
    def post(self, title) -> Task:
        row = Task(title=title)
        Session.add(row)
        Session.commit()
        return row
    @GET("")
    def get(self, done: bool | None = None) -> list[Task]:
        query = Session.query(Task).order_by(Task.id)
        if done is not None:
            query = query.filter(Task.done == done)
        return query.all()
    @POST("complete")
    def complete(self, id) -> Task:
        row = Session.get(Task, id)
        if row is None:
            raise NotFoundError(f"task {id} does not exist")
        row.done = True
        Session.commit()
        return row


api = Stackemic(
    "tracker",
    stacks=[Task],
    database=SQLite("tracker.db"),
    prefix="/api",
    mode="dev",
    schema_management={"mode": "bootstrap"},
    adapters=[StarletteAdapter(), TyperAdapter()],
    policy_defaults={"auth": {"enabled": False, "required": False}},
)

app = api.app
"""

CLI_CH2 = """
from __future__ import annotations

import sys

from app import api

cli = api.typer.application(
    "tracker",
    endpoints={"Task.post": {}, "Task.get": {}, "Task.complete": {}},
)


def main(argv: list[str] | None = None) -> int:
    return api.cli.main(
        sys.argv[1:] if argv is None else argv,
        application="tracker",
    )


if __name__ == "__main__":
    raise SystemExit(main())
"""

APP_CH3 = """
from __future__ import annotations

from stackemic import BaseModel, GET, POST, Session, Stack, Stackemic
from stackemic.adapters.cli import TyperAdapter
from stackemic.adapters.fastmcp import FastMCPAdapter
from stackemic.adapters.starlette import StarletteAdapter
from stackemic.databases import SQLite
from stackemic.errors import NotFoundError
from stackemic.schema import Boolean, Integer, Mapped, String, mapped_column


class Task(Stack(BaseModel)):
    __tablename__ = "tasks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    done: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    @POST("")
    def post(self, title) -> Task:
        row = Task(title=title)
        Session.add(row)
        Session.commit()
        return row
    @GET("")
    def get(self, done: bool | None = None) -> list[Task]:
        query = Session.query(Task).order_by(Task.id)
        if done is not None:
            query = query.filter(Task.done == done)
        return query.all()
    @POST("complete")
    def complete(self, id) -> Task:
        row = Session.get(Task, id)
        if row is None:
            raise NotFoundError(f"task {id} does not exist")
        row.done = True
        Session.commit()
        return row


api = Stackemic(
    "tracker",
    stacks=[Task],
    database=SQLite("tracker.db"),
    prefix="/api",
    mode="dev",
    schema_management={"mode": "bootstrap"},
    adapters=[
        StarletteAdapter(),
        FastMCPAdapter(),
        TyperAdapter(),
    ],
    policy_defaults={"auth": {"enabled": False, "required": False}},
)

app = api.app
"""

MCP_CH3 = """
from __future__ import annotations

import asyncio
import json

from app import api

assistant = api.fastmcp.server(
    "assistant",
    endpoints={"Task.post": {}, "Task.get": {}, "Task.complete": {}},
    access="public",
    transports=("in-process", "streamable-http"),
)


async def demo() -> None:
    async with api.app.router.lifespan_context(api.app):
        async with api.mcp.client("assistant") as client:
            tools = sorted(tool.name for tool in await client.list_tools())
            print("TOOLS=" + json.dumps(tools))
            result = await client.call_tool("task_post", {"title": "Water the plants"})
            print("CREATED=" + json.dumps(result.structured_content))


if __name__ == "__main__":
    asyncio.run(demo())
"""

_HYBRID_MODELS = """
class Task(BaseModel):
    __tablename__ = "tasks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    done: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    project_id: Mapped[int] = mapped_column(Integer, nullable=False)
    @POST("")
    def post(self, project_id, title) -> Task:
        row = Task(project_id=project_id, title=title)
        Session.add(row)
        Session.commit()
        return row
    @GET("")
    def get(self, done: bool | None = None) -> list[Task]:
        query = Session.query(Task).order_by(Task.id)
        if done is not None:
            query = query.filter(Task.done == done)
        return query.all()
    @POST("complete")
    def complete(self, id) -> Task:
        row = Session.get(Task, id)
        if row is None:
            raise NotFoundError(f"task {id} does not exist")
        row.done = True
        Session.commit()
        return row


class Project(BaseModel):
    __tablename__ = "projects"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False, unique=True)


class Tracker(Stack(Task, Project)):
    __route__ = "board"
    @POST("with_project")
    def create_with_project(self, project_name, title):
        if not title.strip():
            raise ValidationError(
                "title cannot be empty",
                details={"field": "title"},
            )
        project = Session.query(Project).filter(Project.name == project_name).first()
        if project is None:
            project = Project(name=project_name)
            Session.add(project)
            Session.flush()
        task = Task(project_id=project.id, title=title)
        Session.add(task)
        Session.commit()
        return {"project": project.name, "task": task}
"""

_APP_CH4_BASE = """
from __future__ import annotations

from stackemic import (
    BaseModel,
    GET,
    POST,
    Session,
    Stack,
    Stackemic,
)
from stackemic.errors import NotFoundError, ValidationError
from stackemic.adapters.cli import TyperAdapter
from stackemic.adapters.fastmcp import FastMCPAdapter
from stackemic.adapters.starlette import StarletteAdapter
from stackemic.databases import SQLite
from stackemic.schema import Boolean, Integer, Mapped, String, mapped_column

HYBRID_MODELS

api = Stackemic(
    "tracker",
    stacks=[Tracker],
    database=SQLite("tracker.db"),
    prefix="/api",
    mode="dev",
    schema_management={"mode": "bootstrap"},
    adapters=[
        StarletteAdapter(),
        FastMCPAdapter(),
        TyperAdapter(),
    ],
    policy_defaults={"auth": {"enabled": False, "required": False}},
)

app = api.app
"""

APP_CH4 = _APP_CH4_BASE.replace("HYBRID_MODELS", _HYBRID_MODELS)

CLI_CH4 = """
from __future__ import annotations

import sys

from app import api

cli = api.typer.application(
    "tracker",
    endpoints={
        "Task.post": {},
        "Task.get": {},
        "Task.complete": {},
        "Tracker.create_with_project": {},
    },
)


def main(argv: list[str] | None = None) -> int:
    return api.cli.main(
        sys.argv[1:] if argv is None else argv,
        application="tracker",
    )


if __name__ == "__main__":
    raise SystemExit(main())
"""

MCP_CH4 = """
from __future__ import annotations

import asyncio
import json

from app import api

assistant = api.fastmcp.server(
    "assistant",
    endpoints={
        "Task.post": {},
        "Task.get": {},
        "Task.complete": {},
        "Tracker.create_with_project": {},
    },
    access="public",
    transports=("in-process", "streamable-http"),
)


async def demo() -> None:
    async with api.app.router.lifespan_context(api.app):
        async with api.mcp.client("assistant") as client:
            tools = sorted(tool.name for tool in await client.list_tools())
            print("TOOLS=" + json.dumps(tools))


if __name__ == "__main__":
    asyncio.run(demo())
"""

_CONSTELLATION_COMMENT = """
class Comment(Constellation):
    __tablename__ = "{primary_table}_comments"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    task_id: Mapped[int] = mapped_column(Integer, nullable=False)
    author: Mapped[str] = mapped_column(String(120), nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False)

    @POST("add")
    def add(self, task_id, author, body) -> Comment:
        row = Comment(task_id=task_id, author=author, body=body)
        Session.add(row)
        Session.commit()
        return row

    @GET("for_task/{task_id}")
    def for_task(self, task_id: int):
        return (
            Session.query(Comment)
            .filter(Comment.task_id == task_id)
            .order_by(Comment.id)
            .all()
        )
"""

_CH5_IMPORT_EDITS = (
    (
        "from stackemic import (\n    BaseModel,\n    GET,\n    POST,",
        "from stackemic import (\n    BaseModel,\n    Constellation,\n    GET,\n    POST,",
    ),
    (
        "from stackemic.schema import Boolean, Integer, Mapped, String, mapped_column",
        "from stackemic.schema import Boolean, Integer, Mapped, String, Text, mapped_column",
    ),
)


def _with_ch5_imports(source: str) -> str:
    for old, new in _CH5_IMPORT_EDITS:
        assert old in source
        source = source.replace(old, new)
    return source


_HYBRID_MODELS_CH5 = _HYBRID_MODELS.replace(
    "class Tracker(Stack(Task, Project)):",
    _CONSTELLATION_COMMENT + "\n\nclass Tracker(Stack(Task, Project, Comment)):",
)

APP_CH5 = _with_ch5_imports(_APP_CH4_BASE).replace("HYBRID_MODELS", _HYBRID_MODELS_CH5)

APP_CH5_VERIFY = (
    _with_ch5_imports(_APP_CH4_BASE)
    .replace("HYBRID_MODELS", _HYBRID_MODELS_CH5)
    .replace(
        '    mode="dev",\n    schema_management={"mode": "bootstrap"},',
        '    mode="prod",',
    )
    .replace(
        '    mode="prod",',
        '    mode="prod",\n    project_root=str(Path(__file__).resolve().parent),',
    )
    .replace(
        "from __future__ import annotations\n",
        "from __future__ import annotations\n\nfrom pathlib import Path\n",
    )
)

_REPORT_FORMATTER_PLAIN = """
class ReportFormatter:
    def summary(self, tasks) -> dict:
        done = sum(1 for task in tasks if task.done)
        return {"total": len(tasks), "done": done, "open": len(tasks) - done}
"""

_SUMMARY_COMPLETE_BLOCK = """    @POST("complete")
    def complete(self, id) -> Task:
        row = Session.get(Task, id)
        if row is None:
            raise NotFoundError(f"task {id} does not exist")
        row.done = True
        Session.commit()
        return row
"""

_SUMMARY_WITH_APP_CTX = (
    _SUMMARY_COMPLETE_BLOCK
    + """
    @GET("summary")
    def summary(self) -> dict:
        tasks = Task.get(self)
        formatter = self.ctx.reports
        return formatter.summary(tasks)
"""
)

_HYBRID_MODELS_CH6 = _HYBRID_MODELS_CH5.replace(_SUMMARY_COMPLETE_BLOCK, _SUMMARY_WITH_APP_CTX)

_APP_CH6_BASE = """
from __future__ import annotations

from stackemic import (
    BaseModel,
    Constellation,
    GET,
    POST,
    Session,
    Stack,
    Stackemic,
)
from stackemic.errors import NotFoundError, ValidationError
from stackemic.adapters.cli import TyperAdapter
from stackemic.adapters.fastmcp import FastMCPAdapter
from stackemic.adapters.starlette import StarletteAdapter
from stackemic.databases import SQLite
from stackemic.schema import Boolean, Integer, Mapped, String, Text, mapped_column

HYBRID_MODELS

REPORT_FORMATTER

api = Stackemic(
    "tracker",
    stacks=[Tracker],
    ctx={"reports": ReportFormatter()},
    database=SQLite("tracker.db"),
    prefix="/api",
    mode="dev",
    schema_management={"mode": "bootstrap"},
    adapters=[
        StarletteAdapter(),
        FastMCPAdapter(),
        TyperAdapter(),
    ],
    policy_defaults={"auth": {"enabled": False, "required": False}},
)

app = api.app
"""

APP_CH6 = _APP_CH6_BASE.replace("HYBRID_MODELS", _HYBRID_MODELS_CH6).replace(
    "REPORT_FORMATTER", _REPORT_FORMATTER_PLAIN
)

CLI_CH6 = """
from __future__ import annotations

import sys

from app import api

cli = api.typer.application(
    "tracker",
    endpoints={
        "Task.post": {},
        "Task.get": {},
        "Task.complete": {},
        "Task.summary": {},
        "Tracker.create_with_project": {},
    },
)


def main(argv: list[str] | None = None) -> int:
    return api.cli.main(
        sys.argv[1:] if argv is None else argv,
        application="tracker",
    )


if __name__ == "__main__":
    raise SystemExit(main())
"""

MCP_CH6 = """
from __future__ import annotations

import asyncio
import json

from app import api

assistant = api.fastmcp.server(
    "assistant",
    endpoints={
        "Task.post": {},
        "Task.get": {},
        "Task.complete": {},
        "Task.summary": {},
        "Tracker.create_with_project": {},
    },
    access="public",
    transports=("in-process", "streamable-http"),
)


async def demo() -> None:
    async with api.app.router.lifespan_context(api.app):
        async with api.mcp.client("assistant") as client:
            tools = sorted(tool.name for tool in await client.list_tools())
            print("TOOLS=" + json.dumps(tools))
            result = await client.call_tool("task_summary", {})
            print("SUMMARY=" + json.dumps(result.structured_content))


if __name__ == "__main__":
    asyncio.run(demo())
"""

_APP_CH7_BASE = _APP_CH6_BASE.replace(
    '    ctx={"reports": ReportFormatter()},\n',
    '    orbits=[Orbit("reporting", ctx={"formatter": ReportFormatter()})],\n',
).replace(
    "from stackemic import (\n    BaseModel,\n    Constellation,\n    GET,\n    POST,",
    "from stackemic import (\n    BaseModel,\n    Constellation,\n    GET,\n    Orbit,\n    POST,",
)

_HYBRID_MODELS_CH7 = _HYBRID_MODELS_CH6.replace(
    "formatter = self.ctx.reports",
    "formatter = self.ctx.orbits.reporting.formatter",
)

APP_CH7 = _APP_CH7_BASE.replace("HYBRID_MODELS", _HYBRID_MODELS_CH7).replace(
    "REPORT_FORMATTER", _REPORT_FORMATTER_PLAIN
)

_REPORT_FORMATTER_LABELS = """
class ReportFormatter:
    def summary(self, tasks) -> dict:
        done = sum(1 for task in tasks if task.done)
        labels = [getattr(task, "label", task.title) for task in tasks]
        return {
            "total": len(tasks),
            "done": done,
            "open": len(tasks) - done,
            "labels": labels,
        }
"""

PLUGINS_CH8 = """
from __future__ import annotations

from typing import Any

from stackemic.plugins.sdk import ModelAugmentation, PluginContext, PluginContribution


class TaskTools:
    name = "task_tools"

    def build(self, ctx: PluginContext) -> PluginContribution:
        return PluginContribution(
            model_augmentations=(ModelAugmentation(name=self.name, apply=self._apply),)
        )

    def _apply(self, model: type[Any]) -> type[Any]:
        if model.__name__ != "Task":
            return model

        def label(task: Any) -> str:
            mark = "x" if task.done else " "
            return f"[{mark}] {task.title}"

        model.label = property(label)
        return model
"""

_APP_CH8_BASE = _APP_CH7_BASE.replace(
    "from stackemic.adapters.starlette import StarletteAdapter\n",
    "from stackemic.adapters.starlette import StarletteAdapter\n\nfrom plugins import TaskTools\n",
).replace(
    '    orbits=[Orbit("reporting", ctx={"formatter": ReportFormatter()})],\n',
    '    orbits=[Orbit("reporting", ctx={"formatter": ReportFormatter()})],\n'
    "    plugins=[TaskTools()],\n",
)

APP_CH8 = _APP_CH8_BASE.replace("HYBRID_MODELS", _HYBRID_MODELS_CH7).replace(
    "REPORT_FORMATTER", _REPORT_FORMATTER_LABELS
)

APP_CH8_DISABLED = APP_CH8.replace(
    "    plugins=[TaskTools()],\n",
    "    plugins=[TaskTools()], disabled_plugins=[TaskTools()],\n",
)


# ---------------------------------------------------------------------------
# Harness helpers
# ---------------------------------------------------------------------------


def _environment(project: Path) -> dict[str, str]:
    environment = os.environ.copy()
    # Repository root only: the venv provides stackemic itself, and adapter
    # src fallbacks would shadow the flat project's local modules during the
    # replay (e.g. a top-level `plugins` package in the fastmcp src tree).
    environment["PYTHONPATH"] = os.pathsep.join(
        part for part in (str(ROOT), environment.get("PYTHONPATH", "")) if part
    )
    cache_root = project / "cache"
    cache_root.mkdir(exist_ok=True)
    environment["STACKEMIC_CACHE_DIR"] = str(cache_root)
    return environment


def _write_files(project: Path, mapping: dict[str, str]) -> None:
    for name, source in mapping.items():
        (project / name).write_text(source, encoding="utf-8")
    if not (project / "pyproject.toml").exists():
        (project / "pyproject.toml").write_text(
            '[project]\nname = "project-tracker-tutorial"\nversion = "0.0.0"\n',
            encoding="utf-8",
        )


def _run_python(project: Path, args: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, *args],
        cwd=project,
        env=_environment(project),
        capture_output=True,
        text=True,
        check=False,
    )


# Subprocess harnesses import the installed MCP SDK before loading the flat
# project's mcp.py by file identity, so the local file cannot shadow the SDK.
# This is test infrastructure, not a user-facing import pattern.
_PROJECT_SYSPATH = """
import importlib.util
import sys
from importlib import import_module
from pathlib import Path

project = Path({project!r}).resolve()
sys.path[:] = [
    entry for entry in sys.path if entry and Path(entry).resolve() != project
]
import mcp  # the installed SDK owns this public module name
sys.path.append(str(project))
"""


def _run_cli(project: Path, args: list[str]) -> str:
    harness = (
        _PROJECT_SYSPATH.format(project=str(project))
        + f"""
import sys

import_module("app")
spec = importlib.util.spec_from_file_location("_tutorial_cli", project / "cli.py")
module = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = module
spec.loader.exec_module(module)
raise SystemExit(module.main({args!r}))
"""
    )
    completed = _run_python(project, ["-c", harness])
    assert completed.returncode == 0, completed.stderr or completed.stdout
    return completed.stdout


def _run_mcp(project: Path) -> str:
    harness = (
        _PROJECT_SYSPATH.format(project=str(project))
        + """
import asyncio

import_module("app")
spec = importlib.util.spec_from_file_location("_tutorial_mcp", project / "mcp.py")
module = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = module
spec.loader.exec_module(module)
asyncio.run(module.demo())
"""
    )
    completed = _run_python(project, ["-c", harness])
    assert completed.returncode == 0, completed.stderr or completed.stdout
    return completed.stdout


def _revise(project: Path, message: str) -> None:
    """Run what `alembic revision --autogenerate` runs, for the app of the project."""

    harness = (
        _PROJECT_SYSPATH.format(project=str(project))
        + f"""
from app import api
from stackemic.databases.migrations import create_revision
from stackemic.runtime.services.schema_management.target import migration_target

create_revision(migration_target(api), app=api, message={message!r})
"""
    )
    completed = _run_python(project, ["-c", harness])
    assert completed.returncode == 0, completed.stderr or completed.stdout


def _run_http_stage(project: Path, body: str) -> str:
    harness = f"""
from stackemic.tooling.testing.helpers import LifespanTestClient
from app import api

assert api.project_root == Path.cwd().resolve()
with LifespanTestClient(api.app, raise_server_exceptions=False) as client:
{textwrap.indent(textwrap.dedent(body).strip(), "    ")}
"""
    harness = _PROJECT_SYSPATH.format(project=str(project)) + "from pathlib import Path\n" + harness
    completed = _run_python(project, ["-c", harness])
    assert completed.returncode == 0, completed.stderr or completed.stdout
    return completed.stdout


def _stdout_line(output: str, prefix: str) -> list:
    line = next(line for line in output.splitlines() if line.startswith(prefix))
    return json.loads(line.removeprefix(prefix))


# ---------------------------------------------------------------------------
# The continuous chapter replay
# ---------------------------------------------------------------------------


def test_tracker_tutorial_chapters_build_one_evolving_project(tmp_path: Path) -> None:
    project = tmp_path

    # -- Chapter 1: the Task stack over HTTP; rows survive restarts. ---------
    _write_files(project, {"app.py": APP_CH1})
    _revise(project, "initial schema")
    _run_http_stage(
        project,
        """
        created = client.post("/api/tasks", json={"title": "Buy oat milk"})
        assert created.status_code == 201
        assert created.json()["done"] is False
        listed = client.get("/api/tasks")
        assert listed.status_code == 200
        assert [row["title"] for row in listed.json()] == ["Buy oat milk"]
        completed = client.post("/api/tasks/complete", json={"id": 1})
        assert completed.status_code == 201
        assert completed.json()["done"] is True
        missing = client.post("/api/tasks/complete", json={"id": 99})
        assert missing.status_code == 404
        """,
    )
    _run_http_stage(
        project,
        """
        listed = client.get("/api/tasks")
        assert listed.status_code == 200
        assert len(listed.json()) == 1
        assert listed.json()[0]["done"] is True
        """,
    )

    # -- Chapter 2: the named CLI application over the same records. ---------
    _write_files(project, {"app.py": APP_CH2, "cli.py": CLI_CH2})
    help_output = _run_cli(project, ["--help"])
    assert "task" in help_output
    posted = json.loads(_run_cli(project, ["task", "post", "--title", "Book dentist"]))
    assert posted["title"] == "Book dentist"
    assert posted["done"] is False
    listed = json.loads(_run_cli(project, ["task", "get"]))
    assert [row["title"] for row in listed] == ["Buy oat milk", "Book dentist"]
    completed = json.loads(_run_cli(project, ["task", "complete", "--id", "2"]))
    assert completed["done"] is True
    _run_http_stage(
        project,
        """
        listed = client.get("/api/tasks")
        assert [row["done"] for row in listed.json()] == [True, True]
        """,
    )

    # -- Chapter 3: the named MCP server over the same records. --------------
    _write_files(project, {"app.py": APP_CH3, "mcp.py": MCP_CH3})
    mcp_output = _run_mcp(project)
    tools = _stdout_line(mcp_output, "TOOLS=")
    assert tools == ["task_complete", "task_get", "task_post"]
    created = _stdout_line(mcp_output, "CREATED=")
    assert created["title"] == "Water the plants"
    _run_http_stage(
        project,
        """
        listed = client.get("/api/tasks")
        assert [row["title"] for row in listed.json()] == [
            "Buy oat milk",
            "Book dentist",
            "Water the plants",
        ]
        """,
    )
    cli_listed = json.loads(_run_cli(project, ["task", "get"]))
    assert len(cli_listed) == 3

    # -- Chapter 4: the announced reset, then Project+Task via the hybrid. ---
    (project / "tracker.db").unlink()
    _write_files(project, {"app.py": APP_CH4, "cli.py": CLI_CH4, "mcp.py": MCP_CH4})
    _revise(project, "add projects")
    _run_cli(
        project,
        ["tracker", "create-with-project", "--project-name", "Errands", "--title", "Buy oat milk"],
    )
    _run_cli(project, ["task", "post", "--project-id", "1", "--title", "Book dentist"])
    _run_cli(project, ["task", "complete", "--id", "2"])
    _run_http_stage(
        project,
        """
        hybrid = client.post(
            "/api/board/with_project",
            json={"project_name": "Home", "title": "Fix the tap"},
        )
        assert hybrid.status_code == 201
        body = hybrid.json()
        assert body["project"] == "Home"
        assert body["task"]["title"] == "Fix the tap"
        rejected = client.post(
            "/api/board/with_project",
            json={"project_name": "Home", "title": "   "},
        )
        assert rejected.status_code == 422
        assert rejected.json()["detail"]["code"] == "validation_failed"
        tasks = client.get("/api/tasks")
        assert len(tasks.json()) == 3
        open_tasks = client.get("/api/tasks", params={"done": False})
        assert len(open_tasks.json()) == 2
        """,
    )
    hybrid_cli = json.loads(
        _run_cli(
            project,
            [
                "tracker",
                "create-with-project",
                "--project-name",
                "Errands",
                "--title",
                "Second errand",
            ],
        )
    )
    assert hybrid_cli["project"] == "Errands"

    # -- Chapter 5: the additive Comment constellation; restart, no reset. ---
    _write_files(project, {"app.py": APP_CH5})
    _revise(project, "add comments")
    _run_http_stage(
        project,
        """
        listed = client.get("/api/tasks")
        assert listed.status_code == 200
        assert [row["title"] for row in listed.json()] == [
            "Buy oat milk",
            "Book dentist",
            "Fix the tap",
            "Second errand",
        ]
        first = client.post(
            "/api/tasks_comments/add",
            json={"task_id": 1, "author": "Ada", "body": "Oat version only"},
        )
        assert first.status_code == 201
        second = client.post(
            "/api/tasks_comments/add",
            json={"task_id": 1, "author": "Grace", "body": "Reminder set"},
        )
        assert second.status_code == 201
        comments = client.get("/api/tasks_comments/for_task/1")
        assert comments.status_code == 200
        assert [row["author"] for row in comments.json()] == ["Ada", "Grace"]
        still_listed = client.get("/api/tasks")
        assert [row["title"] for row in still_listed.json()] == [
            "Buy oat milk",
            "Book dentist",
            "Fix the tap",
            "Second errand",
        ]
        """,
    )

    # -- Chapter 6: one shared report formatter through the app context. -----
    _write_files(project, {"app.py": APP_CH6, "cli.py": CLI_CH6, "mcp.py": MCP_CH6})
    expected = {"total": 4, "done": 1, "open": 3}
    _run_http_stage(
        project,
        f"""
        response = client.get("/api/tasks/summary")
        assert response.status_code == 200
        assert response.json() == {expected!r}
        """,
    )
    assert json.loads(_run_cli(project, ["task", "summary"])) == expected
    assert _stdout_line(_run_mcp(project), "SUMMARY=") == expected

    # -- Chapter 7: the same formatter inside the resource-free reporting
    #     Orbit; identical answers on every surface, no new tables. ----------
    before_models = _run_http_stage(
        project,
        """
        import json
        print("MODELS=" + json.dumps(sorted(api.config.models)))
        """,
    )
    models_before = _stdout_line(before_models, "MODELS=")
    _write_files(project, {"app.py": APP_CH7})
    expected = {"total": 4, "done": 1, "open": 3}
    _run_http_stage(
        project,
        f"""
        response = client.get("/api/tasks/summary")
        assert response.status_code == 200
        assert response.json() == {expected!r}
        import json
        assert sorted(api.orbits) == ["reporting"]
        assert api.orbits["reporting"].slug == "reporting"
        print("MODELS=" + json.dumps(sorted(api.config.models)))
        """,
    )
    assert json.loads(_run_cli(project, ["task", "summary"])) == expected
    assert _stdout_line(_run_mcp(project), "SUMMARY=") == expected
    after_output = _run_http_stage(
        project,
        """
        import json
        print("MODELS=" + json.dumps(sorted(api.config.models)))
        """,
    )
    assert _stdout_line(after_output, "MODELS=") == models_before

    # -- Chapter 8: the plugin-contributed label property and its disable
    #     switch. -------------------------------------------------------------
    _write_files(project, {"plugins.py": PLUGINS_CH8, "app.py": APP_CH8})
    _run_http_stage(
        project,
        """
        response = client.get("/api/tasks/summary")
        assert response.status_code == 200
        labels = response.json()["labels"]
        assert labels[0] == "[ ] Buy oat milk"
        assert labels[1] == "[x] Book dentist"
        assert all(label.startswith("[") for label in labels)
        from app import Project, Task
        assert hasattr(Task, "label")
        assert not hasattr(Project, "label")
        """,
    )
    cli_summary = json.loads(_run_cli(project, ["task", "summary"]))
    assert cli_summary["labels"][1] == "[x] Book dentist"

    # Disabled plugin run: labels fall back to plain titles.
    disabled_project = tmp_path.parent / f"{tmp_path.name}-disabled"
    disabled_project.mkdir()
    _write_files(
        disabled_project,
        {
            "app.py": APP_CH8_DISABLED,
            "plugins.py": PLUGINS_CH8,
            "reporting.py": _REPORT_FORMATTER_LABELS,
        },
    )
    _revise(disabled_project, "initial schema")
    _run_http_stage(
        disabled_project,
        """
        seeded = client.post("/api/board/with_project", json={"project_name": "Errands", "title": "Buy oat milk"})
        assert seeded.status_code == 201
        client.post("/api/tasks/complete", json={"id": 1})
        response = client.get("/api/tasks/summary")
        assert response.status_code == 200
        body = response.json()
        assert body["labels"] == ["Buy oat milk"]
        assert body["done"] == 1
        """,
    )


_CONSTELLATION_FRESH_APP = """
from __future__ import annotations

from stackemic import BaseModel, Constellation, GET, POST, Session, Stack, Stackemic
from stackemic.adapters.starlette import StarletteAdapter
from stackemic.databases import SQLite
from stackemic.schema import Integer, Mapped, String, Text, mapped_column


class Task(BaseModel):
    __tablename__ = "tasks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    title: Mapped[str] = mapped_column(String(200), nullable=False)

    @POST("")
    def post(self, title) -> Task:
        row = Task(title=title)
        Session.add(row)
        Session.commit()
        return row

    @GET("")
    def get(self) -> list[Task]:
        return Session.query(Task).order_by(Task.id).all()


class Comment(Constellation):
    __tablename__ = "{primary_table}_comments"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    task_id: Mapped[int] = mapped_column(Integer, nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False)

    @POST("add")
    def add(self, task_id, body):
        row = Comment(task_id=task_id, body=body)
        Session.add(row)
        Session.commit()
        return row

    @GET("for_task/{task_id}")
    def for_task(self, task_id: int):
        return (
            Session.query(Comment)
            .filter(Comment.task_id == task_id)
            .order_by(Comment.id)
            .all()
        )


api = Stackemic(
    "tracker",
    stacks=[Stack(Task, Comment)],
    database=SQLite("tracker.db"),
    prefix="/api",
    mode="dev",
    schema_management={"mode": "bootstrap"},
    adapters=[StarletteAdapter()],
    policy_defaults={"auth": {"enabled": False, "required": False}},
)

app = api.app
"""

_VERIFY_PROBE = """
import anyio
import json
import sqlite3

from stackemic import SchemaValidationError

from app import api


async def probe() -> None:
    failed = False
    code = ""
    message = ""
    try:
        async with api.app.router.lifespan_context(api.app):
            pass
    except SchemaValidationError as exc:
        failed = True
        code = str(getattr(exc, "code", "") or "")
        message = str(exc)

    tables = [
        row[0]
        for row in sqlite3.connect("tracker.db").execute(
            "SELECT name FROM sqlite_master WHERE type='table' "
            "AND name NOT LIKE '!_stackemic!_%' ESCAPE '!' AND name NOT IN ('alembic_version', 'sqlite_sequence') ORDER BY name"
        )
    ]
    print(
        "VERIFY="
        + json.dumps({"failed": failed, "code": code, "message": message, "tables": tables})
    )


anyio.run(probe)
"""


def test_dev_bootstrap_creates_constellation_table_on_fresh_database(tmp_path: Path) -> None:
    """Chapter 5 regression: dev bootstrap must create composed constellation tables."""

    _write_files(tmp_path, {"app.py": _CONSTELLATION_FRESH_APP})
    _revise(tmp_path, "initial schema")
    output = _run_http_stage(
        tmp_path,
        """
        created = client.post("/api/tasks", json={"title": "Buy oat milk"})
        assert created.status_code == 201
        comment = client.post(
            "/api/tasks_comments/add",
            json={"task_id": 1, "body": "Oat version only"},
        )
        assert comment.status_code == 201
        listed = client.get("/api/tasks_comments/for_task/1")
        assert listed.status_code == 200
        assert [row["body"] for row in listed.json()] == ["Oat version only"]
        import json
        import sqlite3

        tables = [
            row[0]
            for row in sqlite3.connect("tracker.db").execute(
                "SELECT name FROM sqlite_master WHERE type='table' "
                "AND name NOT LIKE '!_stackemic!_%' ESCAPE '!' AND name NOT IN ('alembic_version', 'sqlite_sequence') ORDER BY name"
            )
        ]
        print("TABLES=" + json.dumps(tables))
        """,
    )
    # Exactly one identity per authored model: no duplicate or phantom tables.
    assert _stdout_line(output, "TABLES=") == ["tasks", "tasks_comments"]

    # The created table survives a restart without being recreated.
    _run_http_stage(
        tmp_path,
        """
        listed = client.get("/api/tasks_comments/for_task/1")
        assert listed.status_code == 200
        assert [row["body"] for row in listed.json()] == ["Oat version only"]
        """,
    )


def test_dev_bootstrap_adds_constellation_table_without_resetting_existing_rows(
    tmp_path: Path,
) -> None:
    """Chapter 5 regression: an additive constellation never resets existing rows."""

    project = tmp_path
    _write_files(project, {"app.py": APP_CH4})
    _revise(project, "initial schema")
    _run_http_stage(
        project,
        """
        hybrid = client.post(
            "/api/board/with_project",
            json={"project_name": "Errands", "title": "Buy oat milk"},
        )
        assert hybrid.status_code == 201
        posted = client.post("/api/tasks", json={"project_id": 1, "title": "Book dentist"})
        assert posted.status_code == 201
        """,
    )

    # Restart with the constellation composed; the database is not reset.
    _write_files(project, {"app.py": APP_CH5})
    _revise(project, "add comments")
    output = _run_http_stage(
        project,
        """
        import json
        import sqlite3

        listed = client.get("/api/tasks")
        assert listed.status_code == 200
        assert [row["title"] for row in listed.json()] == ["Buy oat milk", "Book dentist"]
        comment = client.post(
            "/api/tasks_comments/add",
            json={"task_id": 1, "author": "Ada", "body": "Oat version only"},
        )
        assert comment.status_code == 201
        comments = client.get("/api/tasks_comments/for_task/1")
        assert comments.status_code == 200
        assert [row["body"] for row in comments.json()] == ["Oat version only"]
        assert [row["title"] for row in client.get("/api/tasks").json()] == [
            "Buy oat milk",
            "Book dentist",
        ]
        tables = [
            row[0]
            for row in sqlite3.connect("tracker.db").execute(
                "SELECT name FROM sqlite_master WHERE type='table' "
                "AND name NOT LIKE '!_stackemic!_%' ESCAPE '!' AND name NOT IN ('alembic_version', 'sqlite_sequence') ORDER BY name"
            )
        ]
        print("TABLES=" + json.dumps(tables))
        """,
    )
    assert _stdout_line(output, "TABLES=") == ["projects", "tasks", "tasks_comments"]


def test_prod_verify_fails_missing_constellation_schema_and_stays_read_only(
    tmp_path: Path,
) -> None:
    """Chapter 5 regression: verify mode refuses missing constellation schema, read-only."""

    project = tmp_path
    _write_files(project, {"app.py": APP_CH4})
    _revise(project, "initial schema")
    _run_http_stage(
        project,
        """
        hybrid = client.post(
            "/api/board/with_project",
            json={"project_name": "Errands", "title": "Buy oat milk"},
        )
        assert hybrid.status_code == 201
        """,
    )

    _write_files(project, {"app.py": APP_CH5_VERIFY})
    _revise(project, "add comments")
    completed = _run_python(
        project, ["-c", _PROJECT_SYSPATH.format(project=str(project)) + _VERIFY_PROBE]
    )
    assert completed.returncode == 0, completed.stderr or completed.stdout
    probe = _stdout_line(completed.stdout, "VERIFY=")
    assert probe["failed"] is True
    assert probe["code"] == "schema_not_ready"
    assert "stackemic migrate" in probe["message"]
    # Read-only: the missing constellation table was not created.
    assert probe["tables"] == ["projects", "tasks"]
