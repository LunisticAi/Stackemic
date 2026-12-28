"""Local source wheels hold the tracked source only, even next to a stale setuptools build folder."""

from __future__ import annotations

import zipfile
from pathlib import Path

import pytest
from stackemic.tooling.toolbox.local_sources import build_local_dependency_wheels

pytestmark = pytest.mark.integration


def _package(directory: Path) -> None:
    (directory / "support").mkdir(parents=True)
    (directory / "pyproject.toml").write_text(
        '[build-system]\nrequires = ["setuptools>=61"]\nbuild-backend = "setuptools.build_meta"\n'
        '[project]\nname = "support"\nversion = "0.2.0"\ndependencies = []\n'
        '[tool.setuptools]\npackages = ["support"]\n',
        encoding="utf-8",
    )
    (directory / "support" / "__init__.py").write_text("", encoding="utf-8")
    (directory / "support" / "kept.py").write_text("VALUE = 1\n", encoding="utf-8")


def test_a_module_that_only_a_stale_build_folder_holds_is_not_in_the_wheel(
    tmp_path: Path,
) -> None:
    project = tmp_path / "app"
    dependency = tmp_path / "support"
    project.mkdir()
    (project / "pyproject.toml").write_text(
        '[project]\nname = "shop"\nversion = "0.1.0"\n'
        'dependencies = ["support>=0.2,<0.3"]\n'
        '[tool.uv.sources]\nsupport = { path = "../support" }\n',
        encoding="utf-8",
    )
    _package(dependency)
    # An earlier build left build/lib behind; the source no longer has removed.py.
    stale = dependency / "build" / "lib" / "support"
    stale.mkdir(parents=True)
    (stale / "__init__.py").write_text("", encoding="utf-8")
    (stale / "kept.py").write_text("VALUE = 1\n", encoding="utf-8")
    (stale / "removed.py").write_text("GONE = True\n", encoding="utf-8")

    wheels = build_local_dependency_wheels(project, tmp_path / "wheels")

    assert [wheel.name for wheel in wheels] == ["support-0.2.0-py3-none-any.whl"]
    with zipfile.ZipFile(wheels[0]) as archive:
        names = set(archive.namelist())
    assert "support/kept.py" in names
    assert "support/removed.py" not in names
    # Only the wheel reaches the output folder: no source archive is offered to the installer.
    assert sorted(path.name for path in (tmp_path / "wheels").iterdir()) == [
        "support-0.2.0-py3-none-any.whl"
    ]
