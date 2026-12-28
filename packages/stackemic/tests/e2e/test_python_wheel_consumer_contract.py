from __future__ import annotations

import os
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import tomllib
import zipfile
from pathlib import Path
from textwrap import dedent

from stackemic import __version__
from stackemic.tooling.setup.installers import _path_sources

_SUBPROCESS_TIMEOUT_SECONDS = 180


def _clean_project_build(project: Path) -> None:
    build_directory = project / "build"
    if not os.path.lexists(build_directory):
        return
    build_stat = os.lstat(build_directory)
    if stat.S_ISLNK(build_stat.st_mode) or not stat.S_ISDIR(build_stat.st_mode):
        raise AssertionError(f"unsafe build directory: {build_directory}")
    shutil.rmtree(build_directory)


def _wheel_for(dist_dir: Path, distribution: str) -> Path:
    normalized = distribution.replace("-", "_")
    matches = sorted(dist_dir.glob(f"{normalized}-*.whl"))
    if len(matches) != 1:
        raise AssertionError(
            f"expected one {distribution} wheel, found {[path.name for path in matches]}"
        )
    return matches[0]


def _sdist_for(dist_dir: Path, distribution: str) -> Path:
    normalized = distribution.replace("-", "_")
    matches = sorted(dist_dir.glob(f"{normalized}-*.tar.gz"))
    if len(matches) != 1:
        raise AssertionError(
            f"expected one {distribution} source archive, found {[path.name for path in matches]}"
        )
    return matches[0]


def _assert_flat_source_artifacts(dist_dir: Path, distributions: tuple[str, ...]) -> None:
    for distribution in distributions:
        wheel = _wheel_for(dist_dir, distribution)
        with zipfile.ZipFile(wheel) as archive:
            wheel_paths = archive.namelist()
        assert not any("/src/stackemic/" in path for path in wheel_paths), wheel

        sdist = _sdist_for(dist_dir, distribution)
        with tarfile.open(sdist, "r:gz") as archive:
            source_paths = archive.getnames()
        assert not any("/src/stackemic/" in path for path in source_paths), sdist


def _write_provider_project(
    root: Path,
    *,
    distribution: str,
    package: str,
    source: str,
    entry_point: str,
) -> Path:
    project = root / distribution
    package_root = project / "src" / package
    package_root.mkdir(parents=True, exist_ok=True)
    (package_root / "__init__.py").write_text(dedent(source), encoding="utf-8")
    (project / "pyproject.toml").write_text(
        dedent(
            f"""
            [build-system]
            requires = ["setuptools>=77", "wheel"]
            build-backend = "setuptools.build_meta"

            [project]
            name = "{distribution}"
            version = "1.0.0"
            requires-python = ">=3.11"
            dependencies = ["stackemic-core=={__version__}"]

            [project.entry-points."stackemic.plugins"]
            provider = "{entry_point}"

            [tool.setuptools]
            packages = ["{package}"]

            [tool.setuptools.package-dir]
            "" = "src"
            """
        ).lstrip(),
        encoding="utf-8",
    )
    return project


def _build_unpublished_dependencies(repo_root: Path, out_dir: Path) -> None:
    """Build the wheels of setmyvibe and the MCP relay for pip.

    Before the first publication no registry has them, and the repository takes setmyvibe
    from a local folder.
    """
    out_dir.mkdir()
    relay = {"stackemic-fastmcp-relay": repo_root / "packages/adapters/fastmcp/relay"}
    for name, folder in (_path_sources(repo_root) | relay).items():
        build = subprocess.run(
            ["uv", "build", str(folder), "--wheel", "--out-dir", str(out_dir)],
            capture_output=True,
            text=True,
            timeout=_SUBPROCESS_TIMEOUT_SECONDS,
        )
        if build.returncode != 0:
            raise AssertionError(f"{name} wheel build failed\nstderr: {build.stderr}")


def test_python_wheel_consumer_contract() -> None:
    repo_root = Path(__file__).resolve().parents[4]
    if not shutil.which("uv"):
        raise AssertionError("uv is required for wheel consumer contract test")
    clean_env = os.environ.copy()
    clean_env.pop("PYTHONPATH", None)

    with tempfile.TemporaryDirectory() as tmp:
        tmpdir = Path(tmp)
        dist_dir = tmpdir / "dist"
        dist_dir.mkdir(parents=True, exist_ok=True)

        stackemic_project = repo_root / "packages/stackemic"
        installation_project = repo_root / "packages/distributions/stackemic"
        plugin_projects = sorted((repo_root / "packages/plugins").glob("*/pyproject.toml"))
        adapter_projects = sorted(
            project.parent for project in (repo_root / "packages/adapters").glob("*/pyproject.toml")
        )

        orbit_projects = sorted((repo_root / "packages/orbits").glob("*/pyproject.toml"))

        build_projects = [
            stackemic_project,
            installation_project,
            *[project.parent for project in (*plugin_projects, *orbit_projects)],
            *adapter_projects,
        ]
        if not plugin_projects:
            raise AssertionError("no plugin packages found for wheel consumer contract test")

        for project in build_projects:
            _clean_project_build(project)
            build = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "build",
                    "--wheel",
                    "--sdist",
                    "--outdir",
                    str(dist_dir),
                ],
                cwd=project,
                capture_output=True,
                text=True,
                env=clean_env,
                timeout=_SUBPROCESS_TIMEOUT_SECONDS,
            )
            if build.returncode != 0:
                raise AssertionError(
                    f"{project.relative_to(repo_root)} wheel build failed\n"
                    f"stdout: {build.stdout}\nstderr: {build.stderr}"
                )

        third_party_project = _write_provider_project(
            tmpdir,
            distribution="stackemic-third-party-test-plugin",
            package="thirdparty_provider",
            entry_point="thirdparty_provider:ThirdPartyPlugin",
            source="""
            from stackemic.plugins.sdk import (
                ConfiguredPlugin,
                PluginContext,
                PluginContribution,
                plugin_provider,
            )


            @plugin_provider(identity="third-party-test", scopes=("app",))
            class ThirdPartyPlugin(ConfiguredPlugin, name="third-party-test", frozen=False):
                marker: str = "default"

                def build(self, _ctx: PluginContext) -> PluginContribution:
                    return PluginContribution(provided_capabilities=("third-party-test",))
            """,
        )
        invalid_provider_project = _write_provider_project(
            tmpdir,
            distribution="stackemic-invalid-test-plugin",
            package="invalid_provider",
            entry_point="invalid_provider:invalid_provider",
            source="""
            def invalid_provider() -> object:
                return object()
            """,
        )
        for project in (third_party_project, invalid_provider_project):
            build = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "build",
                    "--wheel",
                    "--outdir",
                    str(dist_dir),
                ],
                cwd=project,
                capture_output=True,
                text=True,
                env=clean_env,
                timeout=_SUBPROCESS_TIMEOUT_SECONDS,
            )
            if build.returncode != 0:
                raise AssertionError(
                    f"{project.name} wheel build failed\n"
                    f"stdout: {build.stdout}\nstderr: {build.stderr}"
                )

        unpublished_dir = tmpdir / "unpublished"
        _build_unpublished_dependencies(repo_root, unpublished_dir)
        clean_env["PIP_FIND_LINKS"] = str(unpublished_dir)

        core_wheel = _wheel_for(dist_dir, "stackemic-core")
        installation_wheel = _wheel_for(dist_dir, "stackemic")
        adapter_distributions = tuple(
            tomllib.loads((project / "pyproject.toml").read_text(encoding="utf-8"))["project"][
                "name"
            ]
            for project in adapter_projects
        )
        plugin_distributions = tuple(
            tomllib.loads(project.read_text(encoding="utf-8"))["project"]["name"]
            for project in (*plugin_projects, *orbit_projects)
        )
        standard_distributions = (
            "stackemic-audit",
            "stackemic-events",
            "stackemic-logging",
            "stackemic-middleware",
            "stackemic-ratelimit",
            "stackemic-soft-delete",
            "stackemic-timestamps",
            "stackemic-commands",
            "stackemic-files",
            "stackemic-git",
            "stackemic-projects",
        )
        adapter_wheels = [
            _wheel_for(dist_dir, distribution) for distribution in adapter_distributions
        ]
        lancedb_wheel = _wheel_for(dist_dir, "stackemic-lancedb")
        sqlite_vectors_wheel = _wheel_for(dist_dir, "stackemic-sqlite-vectors")
        webmcp_wheel = _wheel_for(dist_dir, "stackemic-webmcp")
        starlette_wheel = _wheel_for(dist_dir, "stackemic-starlette")
        plugin_wheels = [
            _wheel_for(dist_dir, distribution) for distribution in plugin_distributions
        ]
        _assert_flat_source_artifacts(
            dist_dir,
            (
                *plugin_distributions,
                *adapter_distributions,
            ),
        )
        local_wheels = [*plugin_wheels, *adapter_wheels]
        plugin_wheel_names = {wheel.name.split("-")[0].replace("_", "-") for wheel in plugin_wheels}
        expected_plugin_wheel_names = set(plugin_distributions)
        missing_plugin_wheels = sorted(expected_plugin_wheel_names - plugin_wheel_names)
        if missing_plugin_wheels:
            raise AssertionError(
                "missing plugin wheels for consumer contract test: "
                + ", ".join(missing_plugin_wheels)
            )

        third_party_wheel = _wheel_for(dist_dir, "stackemic-third-party-test-plugin")
        invalid_provider_wheel = _wheel_for(dist_dir, "stackemic-invalid-test-plugin")
        matrix_cases: list[str] = []

        def isolated_python(label: str) -> Path:
            venv_dir = tmpdir / f"{label}-venv"
            result = subprocess.run(
                [sys.executable, "-m", "venv", str(venv_dir)],
                cwd=repo_root,
                capture_output=True,
                text=True,
                env=clean_env,
                timeout=_SUBPROCESS_TIMEOUT_SECONDS,
            )
            if result.returncode != 0:
                raise AssertionError(
                    f"{label} venv creation failed\nstdout: {result.stdout}\nstderr: {result.stderr}"
                )
            return venv_dir / ("Scripts/python.exe" if os.name == "nt" else "bin/python")

        def install_and_smoke(
            label: str,
            install_paths: list[Path],
            script: str,
        ) -> None:
            python = isolated_python(label)
            install = subprocess.run(
                [str(python), "-m", "pip", "install", *map(str, install_paths)],
                cwd=repo_root,
                capture_output=True,
                text=True,
                env=clean_env,
                timeout=_SUBPROCESS_TIMEOUT_SECONDS,
            )
            if install.returncode != 0:
                raise AssertionError(
                    f"{label} wheel install failed\nstdout: {install.stdout}\nstderr: {install.stderr}"
                )
            smoke = subprocess.run(
                [str(python), "-I", "-c", script],
                cwd=repo_root,
                capture_output=True,
                text=True,
                env=clean_env,
                timeout=_SUBPROCESS_TIMEOUT_SECONDS,
            )
            if smoke.returncode != 0:
                raise AssertionError(
                    f"{label} wheel smoke failed\nstdout: {smoke.stdout}\nstderr: {smoke.stderr}"
                )
            matrix_cases.append(label)

        install_and_smoke(
            "core-only",
            [core_wheel],
            "import importlib.metadata, importlib.util, stackemic; "
            "assert not importlib.metadata.entry_points(group='stackemic.plugins'); "
            "assert importlib.util.find_spec('stackemic.plugins.audit') is None; "
            "assert importlib.util.find_spec('stackemic.plugins.default') is None; "
            "assert importlib.util.find_spec('stackemic.plugins.extra') is None; "
            "assert importlib.util.find_spec('stackemic.adapters.webmcp') is None",
        )

        install_and_smoke(
            "standard-plugins",
            [core_wheel, *[_wheel_for(dist_dir, name) for name in standard_distributions]],
            "import stackemic.plugins.audit; import stackemic.plugins.timestamps; "
            "import stackemic.orbits.files; import stackemic.orbits.projects",
        )
        install_and_smoke(
            "installation",
            [
                installation_wheel,
                core_wheel,
                *[_wheel_for(dist_dir, name) for name in standard_distributions],
                # setmyvibe, a dependency of the setup extra, needs these two.
                *[_wheel_for(dist_dir, name) for name in ("stackemic-cli", "stackemic-fastmcp")],
            ],
            "from importlib.metadata import version; "
            f"assert version('stackemic') == '{__version__}'; "
            f"assert version('stackemic-core') == '{__version__}'; "
            f"assert version('stackemic-audit') == '{__version__}'; "
            f"assert version('stackemic-timestamps') == '{__version__}'; "
            f"assert version('stackemic-git') == '{__version__}'",
        )
        install_and_smoke(
            "webmcp",
            [core_wheel, webmcp_wheel],
            "from stackemic.adapters.webmcp import WebMCPAdapter; "
            "assert WebMCPAdapter.__module__ == 'stackemic.adapters.webmcp.adapter'",
        )
        install_and_smoke(
            "lancedb",
            [core_wheel, lancedb_wheel],
            "import importlib.metadata; "
            "from stackemic.adapters.lancedb import LanceDB; "
            "assert LanceDB; "
            "assert not list(importlib.metadata.entry_points(group='stackemic.adapters'))",
        )
        install_and_smoke(
            "sqlite-vectors",
            [core_wheel, sqlite_vectors_wheel],
            "from importlib import util; "
            "from stackemic.adapters.sqlite_vectors import SQLiteVectors; "
            "assert SQLiteVectors(path='vectors.db').build_vector_backend(files=None).backend; "
            "assert util.find_spec('lancedb') is None",
        )
        install_and_smoke(
            "all-adapters",
            [core_wheel, *adapter_wheels],
            """
from importlib import util
from importlib.metadata import entry_points
from pathlib import Path
from stackemic.adapters.sdk import Adapter

expected = {"cli", "fastapi", "fastmcp", "starlette", "swagger", "webmcp"}
entries = {entry.name: entry for entry in entry_points(group="stackemic.adapters")}
assert set(entries) == expected
for name, entry in entries.items():
    cls = entry.load()
    assert issubclass(cls, Adapter)
    assert cls.__module__ == f"stackemic.adapters.{name}.adapter"
adapter_names = ("cli", "fastapi", "fastmcp", "lancedb", "starlette", "swagger", "webmcp")
for name in adapter_names:
    spec = util.find_spec(f"stackemic.adapters.{name}")
    assert spec is not None and spec.origin is not None
    assert "site-packages" in Path(spec.origin).parts
""",
        )

        isolated_targets = {
            "stackemic-audit": ("stackemic.plugins", "audit"),
            "stackemic-auth": ("stackemic.plugins", "auth"),
            "stackemic-caching": ("stackemic.plugins", "caching"),
            "stackemic-events": ("stackemic.plugins", "events"),
            "stackemic-idempotency": ("stackemic.plugins", "idempotency"),
            "stackemic-logging": ("stackemic.plugins", "logging"),
            "stackemic-middleware": ("stackemic.plugins", "middleware"),
            "stackemic-ratelimit": ("stackemic.plugins", "ratelimit"),
            "stackemic-soft-delete": ("stackemic.plugins", "soft_delete"),
            "stackemic-telemetry": ("stackemic.plugins", "telemetry"),
            "stackemic-timestamps": ("stackemic.plugins", "timestamps"),
        }
        for distribution, (group, entry_name) in isolated_targets.items():
            normalized = distribution.replace("-", "_") + "-"
            matches = [path for path in local_wheels if path.name.startswith(normalized)]
            if not matches:
                raise AssertionError(f"no {distribution} wheel generated for isolated import test")
            install_and_smoke(
                distribution,
                [core_wheel, matches[-1]],
                "import importlib.metadata; "
                f"entries = list(importlib.metadata.entry_points(group={group!r})); "
                f"assert [entry.name for entry in entries] == [{entry_name!r}]; "
                "assert entries[0].load()",
            )

        install_and_smoke(
            "third-party-provider",
            [core_wheel, starlette_wheel, third_party_wheel],
            """
from stackemic import BaseModel, Stack, Stackemic
from stackemic.databases import SQLite
from stackemic.plugins.sdk import PluginConfigurationError, discover_plugin_providers
from thirdparty_provider import ThirdPartyPlugin

providers = discover_plugin_providers()
provider = next(item for item in providers if item.metadata.identity == "third-party-test")
first = provider.create()
second = provider.create()
assert first is not None and second is not None and first is not second
assert provider.metadata.distribution == "stackemic-third-party-test-plugin"


class Item(BaseModel):
    __tablename__ = "items"
    id: int


def make_app(name, *, stacks=None, **kwargs):
    return Stackemic(
        name,
        stacks=stacks or [Stack(Item)],
        database=SQLite(":memory:"),
        adapters=["starlette"],
        policy_defaults={"auth": {"enabled": False}},
        auth_policy=lambda spec, request, config: None,
        **kwargs,
    )


automatic = make_app("automatic")
automatic_state = next(
    state for state in automatic.plugin_states if state.identity == "third-party-test"
)
assert automatic_state.source == "installed"
assert automatic_state.status == "ready"
assert automatic_state.distribution == "stackemic-third-party-test-plugin"

override = ThirdPartyPlugin(marker="override")
overridden = make_app("override", plugins=[override])
override_state = next(
    state for state in overridden.plugin_states if state.identity == "third-party-test"
)
assert override_state.source == "explicit"
assert override_state.plugin is override
assert override_state.plugin.marker == "override"

disabled = ThirdPartyPlugin(marker="disabled")
blocked = make_app("disabled", disabled_plugins=[disabled])
disabled_state = next(
    state for state in blocked.plugin_states if state.identity == "third-party-test"
)
assert disabled_state.status == "disabled"
assert disabled_state.source == "disabled"
assert not any(type(plugin).__module__ == "thirdparty_provider" for plugin in blocked.plugins)

try:
    make_app(
        "stack-unsupported",
        stacks=[Stack(Item, plugins=[ThirdPartyPlugin(marker="stack")])],
    )
except PluginConfigurationError as exc:
    assert "does not support 'stack' scope" in str(exc)
else:
    raise AssertionError("app-only installed provider was accepted in stack scope")
""",
        )

        install_and_smoke(
            "invalid-third-party-provider",
            [core_wheel, invalid_provider_wheel],
            """
from stackemic.plugins.sdk import discover_plugin_providers

provider = next(
    item
    for item in discover_plugin_providers()
    if item.metadata.distribution == "stackemic-invalid-test-plugin"
)
try:
    provider.create()
except TypeError as exc:
    assert "not a Plugin instance" in str(exc)
else:
    raise AssertionError("invalid installed provider was accepted")
""",
        )

        venv_dir = tmpdir / "wheel-consumer-venv"
        venv = subprocess.run(
            [sys.executable, "-m", "venv", str(venv_dir)],
            cwd=repo_root,
            capture_output=True,
            text=True,
            env=clean_env,
            timeout=_SUBPROCESS_TIMEOUT_SECONDS,
        )
        if venv.returncode != 0:
            raise AssertionError(
                f"venv creation failed\nstdout: {venv.stdout}\nstderr: {venv.stderr}"
            )

        python_bin = venv_dir / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        pip_install = subprocess.run(
            [
                str(python_bin),
                "-m",
                "pip",
                "install",
                str(installation_wheel),
                str(core_wheel),
                *[str(path) for path in plugin_wheels],
                str(lancedb_wheel),
                str(webmcp_wheel),
                str(starlette_wheel),
                "sqlalchemy",
                "starlette",
                "anyio",
                "httpx",
                "uvicorn",
                *[str(path) for path in adapter_wheels],
            ],
            cwd=repo_root,
            capture_output=True,
            text=True,
            env=clean_env,
            timeout=_SUBPROCESS_TIMEOUT_SECONDS,
        )
        if pip_install.returncode != 0:
            raise AssertionError(
                f"wheel install failed\nstdout: {pip_install.stdout}\nstderr: {pip_install.stderr}"
            )

        app_root = tmpdir / "consumer-app"
        app_root.mkdir(parents=True, exist_ok=True)
        smoke_script = app_root / "python_wheel_consumer_smoke.py"
        smoke_script.write_text(
            (repo_root / "packages/stackemic/tests/e2e/python_wheel_consumer_smoke.py").read_text(
                encoding="utf-8"
            ),
            encoding="utf-8",
        )

        smoke = subprocess.run(
            [
                str(python_bin),
                "-I",
                str(smoke_script),
            ],
            cwd=app_root,
            capture_output=True,
            text=True,
            env=clean_env,
            timeout=_SUBPROCESS_TIMEOUT_SECONDS,
        )
        if smoke.returncode != 0:
            raise AssertionError(
                f"wheel consumer smoke test failed\nstdout: {smoke.stdout}\nstderr: {smoke.stderr}"
            )
        matrix_cases.append("full-consumer")

        editable_python = isolated_python("editable-consumer")
        editable_install = subprocess.run(
            [
                str(editable_python),
                "-m",
                "pip",
                "install",
                *[str(path) for path in [core_wheel, *plugin_wheels, *adapter_wheels]],
            ],
            cwd=repo_root,
            capture_output=True,
            text=True,
            env=clean_env,
            timeout=_SUBPROCESS_TIMEOUT_SECONDS,
        )
        if editable_install.returncode != 0:
            raise AssertionError(
                "editable consumer dependency install failed\n"
                f"stdout: {editable_install.stdout}\nstderr: {editable_install.stderr}"
            )
        editable_projects = [
            stackemic_project,
            *[project.parent for project in (*plugin_projects, *orbit_projects)],
            *adapter_projects,
        ]
        editable_reinstall = subprocess.run(
            [
                str(editable_python),
                "-m",
                "pip",
                "install",
                "--no-deps",
                "--force-reinstall",
                *[
                    argument
                    for project in editable_projects
                    for argument in ("--editable", str(project))
                ],
            ],
            cwd=repo_root,
            capture_output=True,
            text=True,
            env=clean_env,
            timeout=_SUBPROCESS_TIMEOUT_SECONDS,
        )
        if editable_reinstall.returncode != 0:
            raise AssertionError(
                "editable package install failed\n"
                f"stdout: {editable_reinstall.stdout}\nstderr: {editable_reinstall.stderr}"
            )
        editable_roots = {
            "stackemic.adapters.cli": repo_root / "packages/adapters/cli/src",
            "stackemic.adapters.fastapi": repo_root / "packages/adapters/fastapi/src",
            "stackemic.adapters.fastmcp": repo_root / "packages/adapters/fastmcp/src",
            "stackemic.adapters.lancedb": repo_root / "packages/adapters/lancedb/src",
            "stackemic.adapters.sqlite_vectors": repo_root / "packages/adapters/sqlite_vectors/src",
            "stackemic.adapters.starlette": repo_root / "packages/adapters/starlette/src",
            "stackemic.adapters.swagger": repo_root / "packages/adapters/swagger/src",
            "stackemic.adapters.webmcp": repo_root / "packages/adapters/webmcp/src",
            "stackemic.plugins.audit": repo_root / "packages/plugins/audit/src",
            "stackemic.plugins.auth": repo_root / "packages/plugins/auth/src",
            "stackemic.plugins.caching": repo_root / "packages/plugins/caching/src",
            "stackemic.plugins.events": repo_root / "packages/plugins/events/src",
            "stackemic.plugins.idempotency": repo_root / "packages/plugins/idempotency/src",
            "stackemic.plugins.logging": repo_root / "packages/plugins/logging/src",
            "stackemic.plugins.middleware": repo_root / "packages/plugins/middleware/src",
            "stackemic.plugins.ratelimit": repo_root / "packages/plugins/ratelimit/src",
            "stackemic.plugins.soft_delete": repo_root / "packages/plugins/soft_delete/src",
            "stackemic.plugins.telemetry": repo_root / "packages/plugins/telemetry/src",
            "stackemic.plugins.timestamps": repo_root / "packages/plugins/timestamps/src",
            "stackemic.orbits.commands": repo_root / "packages/orbits/commands/src",
            "stackemic.orbits.files": repo_root / "packages/orbits/files/src",
            "stackemic.orbits.git": repo_root / "packages/orbits/git/src",
            "stackemic.orbits.projects": repo_root / "packages/orbits/projects/src",
        }
        editable_root_strings = {name: str(root) for name, root in editable_roots.items()}
        editable_script = (
            "from importlib import util\n"
            "from pathlib import Path\n"
            f"roots = {editable_root_strings!r}\n"
            "for name, root in roots.items():\n"
            "    spec = util.find_spec(name)\n"
            "    assert spec is not None and spec.origin is not None\n"
            "    assert Path(spec.origin).resolve().is_relative_to(Path(root).resolve()), (name, spec.origin)\n"
        )
        editable_smoke = subprocess.run(
            [str(editable_python), "-I", "-c", editable_script],
            cwd=repo_root,
            capture_output=True,
            text=True,
            env=clean_env,
            timeout=_SUBPROCESS_TIMEOUT_SECONDS,
        )
        if editable_smoke.returncode != 0:
            raise AssertionError(
                "editable consumer smoke test failed\n"
                f"stdout: {editable_smoke.stdout}\nstderr: {editable_smoke.stderr}"
            )
        matrix_cases.append("editable-consumer")

        expected_matrix_cases = (
            "core-only",
            "standard-plugins",
            "installation",
            "webmcp",
            "lancedb",
            "sqlite-vectors",
            "all-adapters",
            "stackemic-audit",
            "stackemic-auth",
            "stackemic-caching",
            "stackemic-events",
            "stackemic-idempotency",
            "stackemic-logging",
            "stackemic-middleware",
            "stackemic-ratelimit",
            "stackemic-soft-delete",
            "stackemic-telemetry",
            "stackemic-timestamps",
            "third-party-provider",
            "invalid-third-party-provider",
            "full-consumer",
            "editable-consumer",
        )
        assert tuple(matrix_cases) == expected_matrix_cases, matrix_cases
