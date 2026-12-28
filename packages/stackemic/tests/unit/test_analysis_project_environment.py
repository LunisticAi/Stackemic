from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest
from stackemic.tooling.analysis import AnalyzerConfig
from stackemic.tooling.analysis.metadata_resolver import MetadataResolver
from stackemic.tooling.analysis.project_environment import (
    discover_application_export,
    project_python,
)

FILE_EXPORTS = "stackemic.runtime.application_service.file_exports:application"
WORKER = "stackemic.tooling.analysis.metadata_worker"


def _installed_app_project(root: Path, *, value: str = FILE_EXPORTS, app_file: bool = True) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "pyproject.toml").write_text(
        "[project]\n"
        'name = "shop"\n'
        'version = "0.1.0"\n\n'
        '[project.entry-points."stackemic.apps"]\n'
        f'shop = "{value}"\n',
        encoding="utf-8",
    )
    if app_file:
        (root / "app.py").write_text("api = None\n", encoding="utf-8")
    return root


def _venv_python(root: Path) -> Path:
    """Stand in for a project `.venv` interpreter that runs the test interpreter.

    A symlink would not do: without `pyvenv.cfg` next to it, Python resolves the link
    and starts the base interpreter without this environment's packages.
    """
    executable = (
        root / ".venv" / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
    )
    executable.parent.mkdir(parents=True)
    executable.write_text(f'#!/bin/sh\nexec "{sys.executable}" "$@"\n', encoding="utf-8")
    executable.chmod(0o755)
    return executable


def test_installed_application_export_is_app_api(tmp_path: Path) -> None:
    assert discover_application_export(_installed_app_project(tmp_path)) == ("app", "api")


@pytest.mark.parametrize(
    ("value", "app_file"),
    [
        ("shop.main:create", True),
        (FILE_EXPORTS, False),
    ],
)
def test_application_export_needs_file_exports_and_app_py(
    tmp_path: Path, value: str, app_file: bool
) -> None:
    project = _installed_app_project(tmp_path, value=value, app_file=app_file)
    assert discover_application_export(project) is None


def test_application_export_ignores_missing_or_invalid_pyproject(tmp_path: Path) -> None:
    assert discover_application_export(tmp_path) is None
    (tmp_path / "pyproject.toml").write_text("[project\n", encoding="utf-8")
    assert discover_application_export(tmp_path) is None


def test_project_python_prefers_the_project_virtual_environment(tmp_path: Path) -> None:
    executable = _venv_python(tmp_path)
    assert project_python(tmp_path) == executable


def test_project_python_searches_parents_up_to_the_repository_root(tmp_path: Path) -> None:
    repository = tmp_path / "repository"
    (repository / ".git").mkdir(parents=True)
    executable = _venv_python(repository)
    assert project_python(repository / "backend" / "api") == executable


def test_project_python_stops_at_the_repository_root(tmp_path: Path) -> None:
    _venv_python(tmp_path)
    repository = tmp_path / "repository"
    (repository / ".git").mkdir(parents=True)
    assert project_python(repository / "backend") is None


def _capture_worker(monkeypatch: pytest.MonkeyPatch) -> dict[str, object]:
    captured: dict[str, object] = {}

    class Finished:
        returncode = 0
        stdout = '{"status":"failed","code":"STACKEMIC_METADATA_SOURCE_MISSING","error":"missing"}'
        stderr = ""

    def run(command, **kwargs):
        captured["command"] = command
        captured["env"] = kwargs["env"]
        return Finished()

    monkeypatch.setattr(subprocess, "run", run)
    return captured


def test_resolver_loads_the_installed_application_in_the_project_python(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _installed_app_project(tmp_path / "shop")
    executable = _venv_python(project)
    captured = _capture_worker(monkeypatch)

    MetadataResolver(AnalyzerConfig(project_root=project)).resolve()

    command = captured["command"]
    assert command[:3] == [str(executable), "-m", WORKER]
    assert command[command.index("--module") + 1] == "app"
    assert command[command.index("--symbol") + 1] == "api"


def test_explicit_metadata_settings_win_over_discovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _installed_app_project(tmp_path / "shop")
    _venv_python(project)
    captured = _capture_worker(monkeypatch)

    MetadataResolver(
        AnalyzerConfig(
            project_root=project,
            metadata_module="shop.main",
            metadata_symbol="application",
            metadata_python="/opt/python/bin/python3",
        )
    ).resolve()

    command = captured["command"]
    assert command[:3] == ["/opt/python/bin/python3", "-m", WORKER]
    assert command[command.index("--module") + 1] == "shop.main"
    assert command[command.index("--symbol") + 1] == "application"


def test_resolver_uses_the_current_python_without_a_project_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / ".git").mkdir()
    project = _installed_app_project(tmp_path / "shop")
    captured = _capture_worker(monkeypatch)

    MetadataResolver(AnalyzerConfig(project_root=project)).resolve()

    assert captured["command"][:3] == [sys.executable, "-m", WORKER]


def test_worker_start_errors_name_the_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _installed_app_project(tmp_path / "shop")

    class Crashed:
        returncode = 1
        stdout = ""
        stderr = (
            "Traceback (most recent call last):\nModuleNotFoundError: No module named 'stackemic'\n"
        )

    monkeypatch.setattr(subprocess, "run", lambda command, **kwargs: Crashed())
    result = MetadataResolver(AnalyzerConfig(project_root=project)).resolve()

    assert result.metadata is None
    assert [diagnostic.code for diagnostic in result.diagnostics] == [
        "STACKEMIC_METADATA_SOURCE_MISSING"
    ]
    assert "No module named 'stackemic'" in result.diagnostics[0].message
    assert result.diagnostics[0].severity == "warning"


def test_explicit_application_load_failures_stay_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _installed_app_project(tmp_path / "shop")

    class Failed:
        returncode = 0
        stdout = '{"status":"failed","code":"STACKEMIC_METADATA_SYMBOL_MISSING","error":"missing"}'
        stderr = ""

    monkeypatch.setattr(subprocess, "run", lambda command, **kwargs: Failed())
    result = MetadataResolver(
        AnalyzerConfig(project_root=project, metadata_module="app", metadata_symbol="api")
    ).resolve()

    assert [(item.code, item.severity) for item in result.diagnostics] == [
        ("STACKEMIC_METADATA_SYMBOL_MISSING", "error")
    ]


@pytest.mark.skipif(sys.platform == "win32", reason="the stand-in interpreter is a POSIX script")
def test_installed_application_metadata_loads_from_the_project_environment(tmp_path: Path) -> None:
    project = _installed_app_project(tmp_path / "shop")
    _venv_python(project)
    (project / "app.py").write_text(
        "from pathlib import Path\n"
        "from stackemic.core.identity.project import RuntimeProjectRef\n\n"
        "class Config:\n"
        "    def to_dict(self):\n"
        "        return {\n"
        '            "models": {"app:Item": {"name": "Item", "module": "app",\n'
        '                "tablename": "items", "route_base": "items", "fields": [],\n'
        '                "enums": {}, "indexes": []}},\n'
        '            "routes": [], "stacks": {},\n'
        "        }\n\n"
        "class Runtime:\n"
        "    config = Config()\n\n"
        "api = Runtime()\n"
        'api.runtime_project_ref = RuntimeProjectRef(key="shop", project_root=Path(__file__).parent)\n',
        encoding="utf-8",
    )

    result = MetadataResolver(AnalyzerConfig(project_root=project)).resolve()

    assert result.status == "valid", result.diagnostics
    assert result.metadata is not None
    assert result.metadata.application_id == "shop"
    assert "app:Item" in result.metadata.models


def _app_with_runtime_root(project: Path, runtime_root: str) -> None:
    (project / "app.py").write_text(
        "from pathlib import Path\n"
        "from stackemic.core.identity.project import RuntimeProjectRef\n\n"
        "class Config:\n"
        "    def to_dict(self):\n"
        '        return {"models": {}, "routes": [], "stacks": {}}\n\n'
        "class Runtime:\n"
        "    config = Config()\n\n"
        "api = Runtime()\n"
        f'api.runtime_project_ref = RuntimeProjectRef(key="shop", project_root={runtime_root})\n',
        encoding="utf-8",
    )


@pytest.mark.skipif(sys.platform == "win32", reason="the stand-in interpreter is a POSIX script")
def test_application_root_inside_the_project_belongs_to_the_project(tmp_path: Path) -> None:
    project = _installed_app_project(tmp_path / "shop")
    _venv_python(project)
    _app_with_runtime_root(project, 'Path(__file__).parent / "src" / "shop" / "schema"')

    result = MetadataResolver(AnalyzerConfig(project_root=project)).resolve()

    assert result.status == "valid", result.diagnostics


@pytest.mark.skipif(sys.platform == "win32", reason="the stand-in interpreter is a POSIX script")
def test_application_root_outside_the_project_is_a_mismatch(tmp_path: Path) -> None:
    project = _installed_app_project(tmp_path / "shop")
    _venv_python(project)
    _app_with_runtime_root(project, 'Path(__file__).parent.parent / "other"')

    result = MetadataResolver(AnalyzerConfig(project_root=project)).resolve()

    assert result.status == "application_mismatch"
