"""The examples teach the documented patterns, so these rules keep them there."""

from __future__ import annotations

import ast
import os
import re
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[4]
EXAMPLES = ROOT / "examples"
PROJECTS = {
    "minimal_app": "minimal_app",
    "mcp_cli_entrypoints": "mcp_cli_entrypoints",
    "production_baseline": "production_baseline",
    "project_tracker": "tracker",
}
VERBS = {"GET", "POST", "PUT", "PATCH", "DELETE"}
SCRIPTS = sorted(EXAMPLES.glob("*.py"))
SOURCES = SCRIPTS + sorted(
    path for project in PROJECTS for path in (EXAMPLES / project / "src").rglob("*.py")
)


def _name(path: Path) -> str:
    return path.relative_to(EXAMPLES).as_posix()


def _verb(decorator: ast.expr) -> tuple[str | None, str | None]:
    """Return the HTTP verb and the route string of a decorator."""

    call = decorator if isinstance(decorator, ast.Call) else None
    target = call.func if call else decorator
    if not isinstance(target, ast.Name) or target.id not in VERBS:
        return None, None
    route = call.args[0] if call and call.args else None
    return target.id, route.value if isinstance(route, ast.Constant) else None


@pytest.mark.parametrize("path", SOURCES, ids=_name)
def test_example_source_follows_the_documented_patterns(path: Path) -> None:
    text = path.read_text(encoding="utf-8")
    tree = ast.parse(text)
    problems: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and str(node.module).split(".")[0] == "sqlalchemy":
            problems.append(f"{node.lineno}: import schema helpers from stackemic.schema")
        if isinstance(node, ast.ImportFrom) and str(node.module).startswith("stackemic.core"):
            problems.append(f"{node.lineno}: import the public module, not stackemic.core")
        if not isinstance(node, ast.ClassDef):
            continue
        assignments = {
            target.id
            for item in node.body
            if isinstance(item, ast.Assign)
            for target in item.targets
            if isinstance(target, ast.Name)
        }
        if "__tablename__" in assignments and not ast.get_docstring(node):
            problems.append(f"{node.lineno}: {node.name} has no docstring")
        if "__abstract__" in assignments:
            problems.append(f"{node.lineno}: {node.name} is abstract, so no stack composes it")
        for method in node.body:
            if not isinstance(method, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            verbs = [_verb(decorator) for decorator in method.decorator_list]
            verbs = [verb for verb in verbs if verb[0]]
            root_verb = "__tablename__" in assignments and method.name.upper() in VERBS
            if not verbs and not root_verb:
                continue
            if not ast.get_docstring(method):
                problems.append(f"{method.lineno}: {method.name} has no docstring")
            for _verb_name, route in verbs:
                if route is not None and (route == "" or route == method.name):
                    problems.append(f"{method.lineno}: {method.name} repeats its default route")
    if "Path.cwd()" in text:
        problems.append("Stackemic finds the project root; do not pass Path.cwd()")

    assert problems == []


def test_every_constellation_belongs_to_a_stack() -> None:
    for path in SOURCES:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        classes = [node for node in ast.walk(tree) if isinstance(node, ast.ClassDef)]
        composed = {
            argument.id
            for node in classes
            for base in node.bases
            if isinstance(base, ast.Call)
            for argument in base.args
            if isinstance(argument, ast.Name)
        }
        for node in classes:
            if any(
                isinstance(base, ast.Name) and base.id == "Constellation" for base in node.bases
            ):
                assert node.name in composed, f"{_name(path)}: {node.name} is not composed"


@pytest.mark.parametrize("project", sorted(PROJECTS))
def test_project_example_has_the_src_layout(project: str) -> None:
    root = EXAMPLES / project
    package = root / "src" / PROJECTS[project]
    manifest = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))

    assert sorted(path.name for path in root.glob("*.py")) == []
    app = (package / "app.py").read_text(encoding="utf-8")
    assert re.search(r"^api = Stackemic\(", app, re.MULTILINE)
    assert re.search(r"^app = ", app, re.MULTILINE)
    assert list((package / "domains").glob("*/stack.py"))
    assert (root / "README.md").is_file()

    (application,) = manifest["project"]["entry-points"]["stackemic.apps"].values()
    assert application == f"{PROJECTS[project]}.app:api"
    environment = (root / "migrations/env.py").read_text(encoding="utf-8")
    assert f'load_application(config, "{application}")' in environment
    for source in manifest["tool"]["uv"]["sources"].values():
        assert (root / source["path"] / "pyproject.toml").is_file()


def test_examples_index_lists_every_example() -> None:
    index = (EXAMPLES / "README.md").read_text(encoding="utf-8")

    for script in SCRIPTS:
        assert f"| `{script.name}` |" in index
    for project in PROJECTS:
        assert f"({project}/README.md)" in index
    folders = {path.parent.name for path in EXAMPLES.glob("*/pyproject.toml")}
    assert folders == set(PROJECTS)


@pytest.mark.parametrize("project", sorted(PROJECTS))
def test_project_revisions_match_its_models(project: str, tmp_path: Path) -> None:
    database = tmp_path / "example.db"
    code = f"""
import sys

import stackemic.databases as databases

SQLite = databases.SQLite
databases.SQLite = lambda _path: SQLite({str(database)!r})
from alembic.config import main

main(["upgrade", "heads"])
main(["check"])
"""
    completed = subprocess.run(
        [sys.executable, "-c", code],
        cwd=EXAMPLES / project,
        env={
            **os.environ,
            "PYTHONPATH": str(EXAMPLES / project / "src"),
            "STACKEMIC_CACHE_DIR": str(tmp_path / "cache"),
            "STACKEMIC_PRODUCTION_BASELINE_DATABASE": str(database),
            "STACKEMIC_PRODUCTION_BASELINE_DISABLE_OBSERVABILITY": "1",
        },
        capture_output=True,
        text=True,
        check=False,
    )

    assert completed.returncode == 0, completed.stderr or completed.stdout
    assert "No new upgrade operations detected." in completed.stdout + completed.stderr
