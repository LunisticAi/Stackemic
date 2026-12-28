"""Root application interface files never shadow installed top-level modules.

An application keeps ``app.py``, ``mcp.py`` and ``cli.py`` at its project root. Python puts that
root first on ``sys.path`` for ``python -c`` and for pytest, so without the finder that
``stackemic-core`` installs, ``import mcp`` loads the root interface file instead of the MCP SDK.
Each test starts a fresh interpreter that processes the shipped ``.pth`` file the way site
startup does, from a site directory that also holds the application distribution metadata.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path

import pytest
from stackemic.runtime.application_service.file_exports import (
    ADAPTER_APPLICATION_EXPORT_VALUE,
    APPLICATION_EXPORT_VALUE,
)

PACKAGE_ROOT = Path(__file__).resolve().parents[2]
FINDER_PTH = PACKAGE_ROOT / "_stackemic_import_finder.pth"
SHADOWED = "the root interface file was imported"


def _project(
    tmp_path: Path,
    *,
    editable: bool = True,
    group: str = "stackemic.adapter-applications",
    interface_body: str = f"raise RuntimeError({SHADOWED!r})\n",
) -> tuple[Path, Path]:
    root = tmp_path / "project"
    root.mkdir()
    (root / "pyproject.toml").write_text('[project]\nname = "demo-app"\nversion = "0.1.0"\n')
    (root / "app.py").write_text('api = "demo"\nROOT_APP = True\n')
    (root / "mcp.py").write_text(interface_body)
    (root / "cli.py").write_text(f"raise RuntimeError({SHADOWED!r})\n")
    site = tmp_path / "site"
    distribution = site / "demo_app-0.1.0.dist-info"
    distribution.mkdir(parents=True)
    (distribution / "METADATA").write_text(
        "Metadata-Version: 2.1\nName: demo-app\nVersion: 0.1.0\n"
    )
    entries = {
        "stackemic.apps": f"demo-app = {APPLICATION_EXPORT_VALUE}",
        "stackemic.adapter-applications": f"8-demo-app.mcp = {ADAPTER_APPLICATION_EXPORT_VALUE}",
    }
    groups = ["stackemic.apps"] if group == "stackemic.apps" else list(entries)
    (distribution / "entry_points.txt").write_text(
        "".join(f"[{name}]\n{entries[name]}\n\n" for name in groups)
    )
    (distribution / "direct_url.json").write_text(
        json.dumps({"url": root.as_uri(), "dir_info": {"editable": editable}})
    )
    shutil.copy(FINDER_PTH, site / FINDER_PTH.name)
    return root, site


def _run(
    cwd: Path, site: Path, code: str, *, installed: tuple[Path, ...] = ()
) -> subprocess.CompletedProcess[str]:
    env = {key: value for key, value in os.environ.items() if key != "PYTHONPATH"}
    if installed:
        env["PYTHONPATH"] = os.pathsep.join(str(path) for path in installed)
    bootstrap = f"import site\nsite.addsitedir({str(site)!r})\n{code}"
    return subprocess.run(
        [sys.executable, "-c", bootstrap],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


def _installed_cli(tmp_path: Path) -> Path:
    directory = tmp_path / "installed"
    (directory / "cli").mkdir(parents=True)
    (directory / "cli" / "__init__.py").write_text("INSTALLED_CLI = True\n")
    return directory


def test_import_mcp_from_an_application_root_gives_the_installed_sdk(tmp_path):
    root, site = _project(tmp_path)
    result = _run(root, site, "import mcp, mcp.types\nprint(mcp.__file__)")
    assert result.returncode == 0, result.stderr
    assert not result.stdout.strip().startswith(str(root))
    assert "site-packages" in result.stdout


def test_import_cli_from_an_application_root_gives_an_installed_package(tmp_path):
    root, site = _project(tmp_path)
    result = _run(
        root, site, "import cli\nprint(cli.INSTALLED_CLI)", installed=(_installed_cli(tmp_path),)
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "True"


def test_import_cli_without_an_installed_package_is_not_found(tmp_path):
    root, site = _project(tmp_path)
    result = _run(
        root,
        site,
        "try:\n    import cli\nexcept ModuleNotFoundError as exc:\n    print(exc.name)\n",
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "cli"


def test_app_and_other_root_modules_keep_the_default_import(tmp_path):
    root, site = _project(tmp_path)
    (root / "helpers.py").write_text("ROOT_HELPER = True\n")
    result = _run(root, site, "import app, helpers\nprint(app.ROOT_APP, helpers.ROOT_HELPER)")
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "True True"


@pytest.mark.parametrize(
    ("editable", "group"),
    [(False, "stackemic.adapter-applications"), (True, "stackemic.apps")],
    ids=["not-editable", "no-adapter-applications"],
)
def test_a_root_that_is_not_an_editable_interface_application_keeps_the_default_import(
    tmp_path, editable, group
):
    root, site = _project(tmp_path, editable=editable, group=group)
    result = _run(root, site, "import mcp")
    assert result.returncode != 0
    assert SHADOWED in result.stderr


def test_a_directory_of_no_installed_application_keeps_the_default_import(tmp_path):
    _, site = _project(tmp_path)
    plain = tmp_path / "plain"
    plain.mkdir()
    (plain / "mcp.py").write_text("LOCAL_MCP = True\n")
    result = _run(plain, site, "import mcp\nprint(mcp.LOCAL_MCP)")
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "True"


def test_pytest_in_an_application_root_with_a_tests_package_imports_the_sdk(tmp_path):
    root, site = _project(tmp_path)
    # An own pytest section keeps the run on the project root and the default import mode.
    with (root / "pyproject.toml").open("a") as pyproject:
        pyproject.write("\n[tool.pytest.ini_options]\n")
    tests = root / "tests"
    tests.mkdir()
    (tests / "__init__.py").write_text("")
    (tests / "test_sdk.py").write_text(
        "import mcp\nimport mcp.types\n\n\ndef test_sdk():\n    assert mcp.types.Tool\n"
    )
    result = _run(
        root,
        site,
        "import pytest\n"
        "raise SystemExit(pytest.main(['-q', '-p', 'no:cacheprovider', '--no-cov', 'tests']))\n",
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "1 passed" in result.stdout


def test_the_editable_loader_still_runs_the_root_interface_file(tmp_path):
    root, site = _project(
        tmp_path, interface_body='from app import api\n\nmcp = f"interface of {api}"\n'
    )
    result = _run(
        root,
        site,
        "from importlib.metadata import entry_points\n"
        "from types import SimpleNamespace\n"
        "from stackemic.runtime.application_service.file_exports import (\n"
        "    load_adapter_application_export,\n"
        ")\n"
        "(entry,) = entry_points(group='stackemic.adapter-applications', name='8-demo-app.mcp')\n"
        "print(load_adapter_application_export(entry, SimpleNamespace(name='demo-app')))\n"
        "import mcp\n"
        "print(mcp.__file__)\n",
    )
    assert result.returncode == 0, result.stderr
    exported, sdk = result.stdout.strip().splitlines()
    assert exported == "interface of demo"
    assert not sdk.startswith(str(root))


def _build(source: Path, hook: str, output: Path) -> Path:
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            f"import sys\nfrom setuptools import build_meta\nprint(build_meta.{hook}(sys.argv[1]))",
            str(output),
        ],
        cwd=source,
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    assert result.returncode == 0, result.stderr[-2000:]
    return output / result.stdout.strip().splitlines()[-1]


@pytest.mark.slow
def test_the_core_wheel_and_its_editable_wheel_ship_the_finder(tmp_path):
    source = tmp_path / "stackemic"
    shutil.copytree(
        PACKAGE_ROOT,
        source,
        ignore=shutil.ignore_patterns("tests", "*.egg-info", "__pycache__", "build", "dist"),
    )
    expected = FINDER_PTH.read_bytes()
    # Build the wheel from the sdist, the way a frontend such as ``uv build`` does.
    sdist = _build(source, "build_sdist", tmp_path / "sdist")
    with tarfile.open(sdist) as archive:
        archive.extractall(tmp_path / "unpacked", filter="data")
    (unpacked,) = (tmp_path / "unpacked").iterdir()
    wheel = _build(unpacked, "build_wheel", tmp_path / "wheel")
    with zipfile.ZipFile(wheel) as archive:
        assert archive.read(FINDER_PTH.name) == expected
        assert "_stackemic_import_finder.py" in archive.namelist()
    editable = _build(source, "build_editable", tmp_path / "editable")
    with zipfile.ZipFile(editable) as archive:
        assert archive.read(FINDER_PTH.name) == expected
