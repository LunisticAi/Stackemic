"""The app graph state: one problem at the app, the failing line, stale drift, the status."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest
from stackemic.tooling.analysis import AnalyzerConfig, ProjectAnalyzer
from stackemic.tooling.analysis.metadata_resolver import MetadataResolveResult
from stackemic.tooling.analysis.metadata_types import (
    MetadataArtifacts,
    MetadataDiagnostic,
    MetadataModel,
    MetadataRoute,
    MetadataSnapshot,
    MetadataSource,
)

APP = """from stackemic import BaseModel, GET, Stack, Stackemic
from stackemic.databases import SQLite
import payments


class Users(Stack(BaseModel)):
    __tablename__ = "users"

    @GET("recent")
    def recent(self) -> list[BaseModel]:
        return []


api = Stackemic("shop", stacks=[Users], database=SQLite("shop.db"))
"""

OTHER = """from stackemic import BaseModel


class Note(BaseModel):
    __tablename__ = "notes"
"""


class _Resolver:
    def __init__(self, result: MetadataResolveResult) -> None:
        self.result = result
        self.calls = 0

    def resolve(self) -> MetadataResolveResult:
        self.calls += 1
        return self.result


def _failed(project: Path) -> MetadataResolveResult:
    return MetadataResolveResult(
        status="invalid",
        diagnostics=(
            MetadataDiagnostic(
                code="STACKEMIC_METADATA_IMPORT_FAILED",
                message="The app graph did not load: ModuleNotFoundError: No module named 'payments'",
                severity="warning",
                location=(str(project / "app.py"), 3),
            ),
        ),
        metadata=None,
        provenance="module",
    )


def _loaded(project: Path) -> MetadataResolveResult:
    snapshot = MetadataSnapshot(
        config={},
        models={
            "app:Users": MetadataModel(
                name="Users", module="app", tablename="users", route_base="users"
            )
        },
        routes=(
            MetadataRoute(
                id="recent",
                owner="Users",
                path="/api/users/latest",
                http_method="GET",
                method_name="recent",
                owner_id="app:Users",
            ),
        ),
        stacks={},
        source=MetadataSource(),
        artifacts=MetadataArtifacts(),
        application_id="shop",
        application_root=project.resolve(),
    )
    return MetadataResolveResult(
        status="valid", diagnostics=(), metadata=snapshot, provenance="module"
    )


@pytest.fixture
def project(tmp_path: Path) -> Path:
    (tmp_path / "app.py").write_text(APP, encoding="utf-8")
    (tmp_path / "notes.py").write_text(OTHER, encoding="utf-8")
    return tmp_path


def _analyzer(project: Path, result: MetadataResolveResult) -> ProjectAnalyzer:
    return ProjectAnalyzer(AnalyzerConfig(project_root=project), resolver=_Resolver(result))


def test_a_graph_failure_is_one_problem_at_the_app_and_one_at_the_failing_line(
    project: Path,
) -> None:
    analyzer = _analyzer(project, _failed(project))
    result = analyzer.analyze_file(project / "app.py")

    graph = [item for item in result.diagnostics if item.code == "STACKEMIC_METADATA_IMPORT_FAILED"]
    positions = sorted((item.range.start_line, item.range.start_col) for item in graph)
    assert positions == [(3, 0), (14, 6)]
    assert all(item.severity == "warning" for item in graph)
    assert "No module named 'payments'" in graph[0].message


def test_other_files_show_no_graph_problem(project: Path) -> None:
    analyzer = _analyzer(project, _failed(project))
    result = analyzer.analyze_file(project / "notes.py")

    assert [
        item.code for item in result.diagnostics if item.code.startswith("STACKEMIC_METADATA")
    ] == []


def test_the_graph_state_reports_the_failure_and_the_load(project: Path) -> None:
    failed = _analyzer(project, _failed(project))
    failed.analyze_file(project / "notes.py")
    state = failed.graph_state()
    assert state.state == "not_loaded"
    assert "No module named 'payments'" in state.message

    loaded = _analyzer(project, _loaded(project))
    loaded.analyze_file(project / "app.py")
    assert loaded.graph_state().state == "loaded"
    assert loaded.graph_state().application == "shop"


def test_drift_waits_for_the_file_to_be_saved(project: Path) -> None:
    analyzer = _analyzer(project, _loaded(project))
    path = project / "app.py"

    saved = analyzer.analyze_source(path, APP)
    assert "STACKEMIC_ROUTE_PATH_MISMATCH" in {item.code for item in saved.diagnostics}

    typing = analyzer.analyze_source(path, APP + "\n# typing\n")
    assert not any(item.code.startswith("STACKEMIC_ROUTE_") for item in typing.diagnostics)


def test_reloading_resolves_the_graph_again(project: Path) -> None:
    resolver = _Resolver(_loaded(project))
    analyzer = ProjectAnalyzer(AnalyzerConfig(project_root=project), resolver=resolver)

    analyzer.analyze_file(project / "app.py")
    analyzer.analyze_file(project / "app.py")
    analyzer.invalidate_metadata()
    analyzer.analyze_file(project / "app.py")

    assert resolver.calls == 2


@pytest.mark.skipif(sys.platform == "win32", reason="the stand-in interpreter is a POSIX script")
def test_the_worker_names_the_exception_and_the_failing_line(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "shop"\nversion = "0.1.0"\n\n'
        '[project.entry-points."stackemic.apps"]\n'
        'shop = "stackemic.runtime.application_service.file_exports:application"\n',
        encoding="utf-8",
    )
    (tmp_path / "app.py").write_text(APP, encoding="utf-8")
    interpreter = tmp_path / ".venv" / "bin" / "python"
    interpreter.parent.mkdir(parents=True)
    pythonpath = os.pathsep.join(path for path in sys.path if path)
    interpreter.write_text(
        f'#!/bin/sh\nPYTHONPATH="{pythonpath}" exec "{sys.executable}" "$@"\n', encoding="utf-8"
    )
    interpreter.chmod(0o755)

    analyzer = ProjectAnalyzer(AnalyzerConfig(project_root=tmp_path, metadata_timeout_ms=60_000))
    result = analyzer.analyze_file(tmp_path / "app.py")

    graph = [item for item in result.diagnostics if item.code == "STACKEMIC_METADATA_IMPORT_FAILED"]
    assert sorted(item.range.start_line for item in graph) == [3, 14]
    assert "ModuleNotFoundError: No module named 'payments'" in graph[0].message
    assert ".venv/bin/python" in graph[0].message
