from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest
from stackemic.tooling.analysis.config import AnalyzerConfig
from stackemic.tooling.analysis.repository import RepositoryAnalyzer

REPOSITORY_ROOT = Path(__file__).resolve().parents[4]
EXAMPLES_ROOT = REPOSITORY_ROOT / "examples"


# The complete output of each file: every line shows one result of the documented feature.
SCRIPTS = {
    "quickstart": [
        "routes: [('POST', '/api/users'), ('GET', '/api/users')]",
        "created: 1 Ada",
        "created: 2 Grace",
        "all users: ['Ada', 'Grace']",
        "filtered: ['Grace']",
    ],
    "session_collections": [
        "refused: user Ada already exists",
        "all: ['Ada', 'Grace', 'Edsger']",
        "compilers: ['Grace', 'Edsger']",
    ],
    "constellation_direct_access": [
        "version 1: First text",
        "version 2: Second text",
        "restored text: First text",
        "refused: article 1 has no version 9",
        "history over HTTP: ['First text', 'Second text', 'First text', 'Third text']",
    ],
    "constellation_showcase": [
        "refused: release 1.0 already exists",
        "current release: 1.1",
        "releases: ['1.0', '1.1']",
        "history: ['published 1.0', 'published 1.1']",
    ],
    "vector_search_lancedb": [
        "closest in kitchen: Bread",
        "one group per query: ['Soup', 'Salad']",
        "fuzzy 'cucumbr': ['Salad. Slice the cucumber and add oil.']",
        "everything in garage: ['Brakes']",
    ],
    "embedded_columns_lancedb": [
        "after two inserts: ['Soup', 'Bread']",
        "after an update: ['Bread', 'Soup']",
        "after a delete: ['Soup']",
    ],
    "commands_orbit": [
        "good.py: {'ok': True, 'message': 'no errors'}",
        "bad.py: {'ok': False, 'message': 'SyntaxError: invalid syntax'}",
        "shell: The command is refused: it runs the shell sh. "
        'CommandPolicy(inline_scripts="allow") accepts it',
    ],
    "files_orbit": ["web: ['web/app.ts']", "types: {'.py': 1, '.md': 1, '.ts': 1}"],
    "git_orbit": [
        "history: ['Add bread', 'Add milk']",
        "before: 'Buy milk\\n'",
        "branches: {'.': 'main', 'drafts': 'draft'}",
    ],
    "projects_orbit": [
        "projects: ['root', 'api']",
        "owner of api/app.py: api",
        "files of root: ['pyproject.toml', 'readme.md']",
    ],
}


def test_every_single_file_example_is_run() -> None:
    assert set(SCRIPTS) == {path.stem for path in EXAMPLES_ROOT.glob("*.py")}


def test_examples_have_no_editor_problem(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # An empty trust store: the analyzer reads the source text and imports no application.
    monkeypatch.setattr("stackemic.tooling.trust.trust_file", lambda: tmp_path / "trust.json")
    analyzer = RepositoryAnalyzer(AnalyzerConfig(project_root=EXAMPLES_ROOT))
    problems = [
        (str(path.relative_to(EXAMPLES_ROOT)), item.code, item.message)
        for path in [*EXAMPLES_ROOT.glob("*.py"), *EXAMPLES_ROOT.glob("*/src/**/*.py")]
        for item in analyzer.analyze_file(path).diagnostics
        if item.code != "STACKEMIC_METADATA_WORKSPACE_UNTRUSTED"
    ]
    assert problems == []


def _example_environment(example: str, tmp_path: Path) -> dict[str, str]:
    environment = os.environ.copy()
    parts = (str(EXAMPLES_ROOT / example / "src"), environment.get("PYTHONPATH", ""))
    environment["PYTHONPATH"] = os.pathsep.join(part for part in parts if part)
    environment["STACKEMIC_CACHE_DIR"] = str(tmp_path / "cache")
    return environment


def _run_example(
    example: str, code: str, tmp_path: Path, database: str
) -> subprocess.CompletedProcess[str]:
    """Run code against one project example with its database in tmp_path."""

    prologue = f"""
import stackemic.databases as databases

SQLite = databases.SQLite
databases.SQLite = lambda _path: SQLite({str(tmp_path / database)!r})
"""
    return subprocess.run(
        [sys.executable, "-c", prologue + code],
        cwd=tmp_path,
        env=_example_environment(example, tmp_path),
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.mark.parametrize("script", sorted(SCRIPTS))
def test_single_file_example_runs(script: str, tmp_path: Path) -> None:
    completed = subprocess.run(
        [sys.executable, str(EXAMPLES_ROOT / f"{script}.py")],
        cwd=tmp_path,
        env={**os.environ, "STACKEMIC_CACHE_DIR": str(tmp_path / "cache")},
        capture_output=True,
        text=True,
        check=False,
    )

    assert completed.returncode == 0, completed.stderr or completed.stdout
    assert completed.stdout.splitlines() == SCRIPTS[script]


@pytest.mark.parametrize(
    ("example", "package", "key"),
    [
        ("project_tracker", "tracker", "tracker"),
        ("mcp_cli_entrypoints", "mcp_cli_entrypoints", "mcp-cli-entrypoints"),
    ],
)
def test_cli_and_mcp_modules_share_one_application(
    example: str, package: str, key: str, tmp_path: Path
) -> None:
    code = f"""
from {package} import app, cli, mcp

assert cli.api is app.api and mcp.api is app.api
assert app.api.fastmcp.names() == ({key!r},)
assert app.api.typer.names() == ({key!r},)
assert mcp.mcp is app.api.fastmcp.servers[{key!r}]
assert cli.cli is app.api.cli.applications[{key!r}]
print("SHARED")
"""
    completed = _run_example(example, code, tmp_path, "example.db")

    assert completed.returncode == 0, completed.stderr or completed.stdout
    assert "SHARED" in completed.stdout


def _run_cli(example: str, package: str, args: list[str], tmp_path: Path):
    code = f"""
from typer.testing import CliRunner
from {package}.cli import cli

result = CliRunner().invoke(cli, {args!r})
print(result.output, end="")
raise SystemExit(result.exit_code)
"""
    return _run_example(example, code, tmp_path, "example.db")


def test_entrypoints_cli_registers_and_finds_a_user(tmp_path: Path) -> None:
    def users(*args: str) -> subprocess.CompletedProcess[str]:
        return _run_cli("mcp_cli_entrypoints", "mcp_cli_entrypoints", ["users", *args], tmp_path)

    missing = users("identity", "--person", "Ada")
    assert missing.returncode != 0
    assert "no user is named Ada" in missing.stdout + missing.stderr

    assert users("register", "--person", "Ada").returncode == 0
    found = users("identity", "--person", "Ada")
    assert found.returncode == 0, found.stderr or found.stdout
    assert '"name": "Ada"' in found.stdout


def test_tracker_cli_runs_the_documented_workflow(tmp_path: Path) -> None:
    def tracker(*args: str) -> subprocess.CompletedProcess[str]:
        return _run_cli("project_tracker", "tracker", list(args), tmp_path)

    created = tracker(
        "tracker", "create-with-project", "--project-name", "Errands", "--title", "Buy oat milk"
    )
    assert created.returncode == 0, created.stderr or created.stdout
    comment = ("--author", "Ada", "--body", "Oat version only")
    assert tracker("comment", "add", "--task-id", "1", *comment).returncode == 0
    assert '"body": "Oat version only"' in tracker("comment", "for-task", "1").stdout
    assert '"done": true' in tracker("task", "complete", "--id", "1").stdout
    assert '"[x] Buy oat milk"' in tracker("task", "summary").stdout

    for unknown in (
        ("task", "complete", "--id", "99"),
        ("comment", "add", "--task-id", "99", *comment),
    ):
        refused = tracker(*unknown)
        assert refused.returncode != 0
        assert "task 99 does not exist" in refused.stdout + refused.stderr
