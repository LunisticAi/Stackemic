"""Real uv-tool acceptance for generated application exports in disposable tool dirs."""

from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
from dataclasses import replace
from pathlib import Path

import pytest
from stackemic.runtime.application_service.file_exports import application_payload_key
from stackemic.tooling.cli import main
from stackemic.tooling.toolbox.install import plan_install, verify_installed

ROOT = Path(__file__).resolve().parents[4]


@pytest.fixture(autouse=True)
def trusted_tmp_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Trust the disposable projects of a test in a private trust store."""

    config = tmp_path.parent / f"{tmp_path.name}-config"
    store = config / "stackemic"
    store.mkdir(parents=True)
    (store / "trusted-workspaces.json").write_text(json.dumps([str(tmp_path.resolve())]))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(config))


@pytest.fixture(scope="module")
def local_wheels(tmp_path_factory: pytest.TempPathFactory) -> Path:
    wheels = tmp_path_factory.mktemp("toolbox-dependencies")
    for package in (
        "packages/stackemic",
        "packages/adapters/starlette",
        "packages/adapters/cli",
        "packages/adapters/fastmcp",
        "packages/adapters/fastmcp/relay",
        "packages/adapters/swagger",
    ):
        result = subprocess.run(
            ["uv", "build", "--wheel", "--out-dir", str(wheels), str(ROOT / package)],
            capture_output=True,
            text=True,
            # The native relay compiles with cargo on a cold target directory.
            timeout=600,
        )
        assert result.returncode == 0, result.stderr[-1200:]
    return wheels


def _project(
    tmp_path: Path,
    wheels: Path,
    *,
    named: bool = False,
    multiple: bool = False,
    broken: bool = False,
    swagger: bool = False,
    layout: str = "flat",
) -> Path:
    project = tmp_path / "shop"
    assert (
        main(
            [
                "init",
                str(project),
                "--name",
                "shop",
                "--adapter",
                "starlette",
                "--adapters",
                "cli",
                "fastmcp",
                *(["swagger"] if swagger else []),
                "--layout",
                layout,
                "--no-install",
                "--yes",
            ]
        )
        == 0
    )
    manifest = project / "pyproject.toml"
    dependencies = []
    for package in (
        "stackemic_core",
        "stackemic_starlette",
        "stackemic_cli",
        "stackemic_fastmcp",
        # Local builds of the relay are not on an index; pin the wheel like the others.
        "stackemic_fastmcp_relay",
        *(["stackemic_swagger"] if swagger else []),
    ):
        (wheel,) = wheels.glob(f"{package}-*.whl")
        dependencies.append(f'    "{package.replace("_", "-")} @ {wheel.as_uri()}",')
    content = re.sub(
        r"dependencies = \[.*?\]",
        "dependencies = [\n" + "\n".join(dependencies) + "\n]",
        manifest.read_text(),
        count=1,
        flags=re.S,
    )
    content += "\n[tool.hatch.metadata]\nallow-direct-references = true\n"
    if named:
        content = content.replace('"4-shop.mcp"', '"4-shop.mcp.handler"')
        (project / "mcp.py").write_text(
            'from app import api\n\nhandler = api.fastmcp.server("support", access="public")\n'
        )
    if multiple:
        content = content.replace(
            '"4-shop.mcp" = "stackemic.runtime.application_service.file_exports:adapter_application"',
            '"4-shop.mcp.handler" = "stackemic.runtime.application_service.file_exports:adapter_application"\n'
            '"4-shop.mcp.admin" = "stackemic.runtime.application_service.file_exports:adapter_application"',
        )
        (project / "mcp.py").write_text(
            'from app import api\n\nhandler = api.fastmcp.server("support", access="public")\n'
            'admin = api.fastmcp.server("admin", access="public")\n'
        )
    if broken:
        (project / "mcp.py").write_text("mcp = object()\n")
    manifest.write_text(content)
    return project


def _toolbox(
    project: Path, tmp_path: Path, *args: str
) -> tuple[subprocess.CompletedProcess[str], Path, Path]:
    tool_dir, bin_dir = tmp_path / "tools", tmp_path / "bin"
    neutral = tmp_path / "neutral"
    neutral.mkdir(exist_ok=True)
    env = {
        **os.environ,
        "UV_TOOL_DIR": str(tool_dir),
        "UV_TOOL_BIN_DIR": str(bin_dir),
        "UV_NO_PROGRESS": "1",
    }
    result = subprocess.run(
        [
            str(ROOT / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")),
            "-I",
            "-m",
            "stackemic.tooling.cli",
            "tool",
            args[0],
            args[1],
            str(project),
            *args[2:],
        ],
        cwd=neutral,
        env=env,
        capture_output=True,
        text=True,
        timeout=240,
    )
    return result, tool_dir, bin_dir


def test_http_only_project_plans_and_installs(tmp_path: Path, local_wheels: Path) -> None:
    project = tmp_path / "web"
    assert (
        main(
            [
                "init",
                str(project),
                "--name",
                "web",
                "--adapter",
                "starlette",
                "--packs",
                "--no-install",
                "--yes",
            ]
        )
        == 0
    )
    manifest = project / "pyproject.toml"
    dependencies = []
    for package in ("stackemic_core", "stackemic_starlette"):
        (wheel,) = local_wheels.glob(f"{package}-*.whl")
        dependencies.append(f'    "{package.replace("_", "-")} @ {wheel.as_uri()}",')
    content = re.sub(
        r"dependencies = \[.*?\]",
        "dependencies = [\n" + "\n".join(dependencies) + "\n]",
        manifest.read_text(),
        count=1,
        flags=re.S,
    )
    manifest.write_text(content + "\n[tool.hatch.metadata]\nallow-direct-references = true\n")
    env = {
        **os.environ,
        "UV_TOOL_DIR": str(tmp_path / "tools"),
        "UV_TOOL_BIN_DIR": str(tmp_path / "bin"),
        "UV_NO_PROGRESS": "1",
    }
    python = str(ROOT / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python"))

    def tool(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [python, "-I", "-m", "stackemic.tooling.cli", "tool", *args],
            env=env,
            capture_output=True,
            text=True,
            timeout=240,
        )

    planned = tool("plan", str(project))
    assert planned.returncode == 0, planned.stderr[-1400:]
    assert json.loads(planned.stdout)["surfaces"] == [{"interface": "http", "name": "starlette"}]
    assert tool("install", str(project)).returncode == 0
    assert (tmp_path / "bin" / "web-serve").is_file()
    assert tool("doctor", "web").returncode == 0


def test_isolated_install_resolves_local_path_dependency_and_keeps_rollback_wheels(
    tmp_path: Path,
    local_wheels: Path,
) -> None:
    project = _project(tmp_path, local_wheels)
    support = tmp_path / "shop-support"
    (support / "src" / "shop_support").mkdir(parents=True)
    (support / "src" / "shop_support" / "__init__.py").write_text("value = 1\n")
    (support / "pyproject.toml").write_text(
        '[build-system]\nrequires = ["hatchling"]\nbuild-backend = "hatchling.build"\n'
        '[project]\nname = "shop-support"\nversion = "0.2.0"\n'
    )
    manifest = project / "pyproject.toml"
    manifest.write_text(
        manifest.read_text().replace(
            "dependencies = [", 'dependencies = [\n    "shop-support>=0.2,<0.3",', 1
        )
        + '\n[tool.uv.sources]\nshop-support = { path = "../shop-support" }\n'
    )
    (project / "mcp.py").write_text(
        "from shop_support import value\nfrom app import api\nmcp = api.fastmcp.server()\n"
    )
    result, tool_dir, _ = _toolbox(project, tmp_path, "mcp", "install")
    assert result.returncode == 0, result.stderr[-1600:]
    python = tool_dir / "shop" / "bin" / "python"
    installed = subprocess.run(
        [str(python), "-I", "-c", "import shop_support; print(shop_support.value)"],
        capture_output=True,
        text=True,
    )
    assert installed.returncode == 0 and installed.stdout.strip() == "1"
    state = json.loads(
        (tool_dir.parent / f".{tool_dir.name}-stackemic-apps" / "shop.json").read_text()
    )
    assert len(state["local_wheels"]) == 1
    assert Path(state["local_wheels"][0]).is_file()
    manifest.write_text(manifest.read_text().replace('version = "0.1.0"', 'version = "0.1.1"'))
    (support / "pyproject.toml").write_text(
        (support / "pyproject.toml").read_text().replace('version = "0.2.0"', 'version = "0.2.1"')
    )
    (support / "src" / "shop_support" / "__init__.py").write_text("value = 2\n")
    (project / "mcp.py").write_text("mcp = object()\n")
    env = {
        **os.environ,
        "UV_TOOL_DIR": str(tool_dir),
        "UV_TOOL_BIN_DIR": str(tmp_path / "bin"),
        "UV_NO_PROGRESS": "1",
    }
    restored = subprocess.run(
        [
            str(ROOT / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")),
            "-I",
            "-m",
            "stackemic.tooling.cli",
            "tool",
            "upgrade",
            "shop",
        ],
        env=env,
        capture_output=True,
        text=True,
        timeout=240,
    )
    assert restored.returncode != 0 and "previous wheel restored" in restored.stderr
    prior = subprocess.run(
        [str(python), "-I", "-c", "import shop_support; print(shop_support.value)"],
        capture_output=True,
        text=True,
    )
    assert prior.returncode == 0 and prior.stdout.strip() == "1"
    assert Path(state["local_wheels"][0]).is_file()
    removed = subprocess.run(
        [
            str(ROOT / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")),
            "-I",
            "-m",
            "stackemic.tooling.cli",
            "tool",
            "uninstall",
            "shop",
        ],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert removed.returncode == 0, removed.stderr
    assert not Path(state["local_wheels"][0]).exists()


def test_isolated_tool_uses_git_pin_and_requested_extra_from_lock(
    tmp_path: Path,
    local_wheels: Path,
) -> None:
    project = _project(tmp_path, local_wheels)
    git_source = tmp_path / "shop-git"
    (git_source / "src" / "shop_git").mkdir(parents=True)
    (git_source / "src" / "shop_git" / "__init__.py").write_text('value = "git"\n')
    (git_source / "pyproject.toml").write_text(
        '[build-system]\nrequires = ["hatchling"]\nbuild-backend = "hatchling.build"\n'
        '[project]\nname = "shop-git"\nversion = "0.2.0"\n'
        '[project.optional-dependencies]\naudit = ["shop-addon>=0.1"]\n'
    )
    subprocess.run(["git", "init", "-q", str(git_source)], check=True)
    subprocess.run(["git", "-C", str(git_source), "add", "."], check=True)
    subprocess.run(
        [
            "git",
            "-C",
            str(git_source),
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.invalid",
            "commit",
            "-qm",
            "source",
        ],
        check=True,
    )
    revision = subprocess.check_output(
        ["git", "-C", str(git_source), "rev-parse", "HEAD"], text=True
    ).strip()
    addon = tmp_path / "shop-addon"
    (addon / "src" / "shop_addon").mkdir(parents=True)
    (addon / "src" / "shop_addon" / "__init__.py").write_text('value = "extra"\n')
    (addon / "pyproject.toml").write_text(
        '[build-system]\nrequires = ["hatchling"]\nbuild-backend = "hatchling.build"\n'
        '[project]\nname = "shop-addon"\nversion = "0.1.0"\n'
    )
    manifest = project / "pyproject.toml"
    manifest.write_text(
        manifest.read_text().replace(
            "dependencies = [",
            'dependencies = [\n    "shop-git[audit]>=0.2,<0.3",\n    "shop-addon>=0.1",',
            1,
        )
        + "\n[tool.uv.sources]\n"
        + f'shop-git = {{ git = "{git_source.as_uri()}", rev = "{revision}" }}\n'
        + 'shop-addon = { path = "../shop-addon" }\n'
    )
    (project / "mcp.py").write_text(
        "from shop_git import value\nfrom shop_addon import value as addon\n"
        "from app import api\nmcp = api.fastmcp.server()\n"
    )
    result, tool_dir, _ = _toolbox(project, tmp_path, "mcp", "install")
    assert result.returncode == 0, result.stderr[-1600:]
    python = tool_dir / "shop" / "bin" / "python"
    installed = subprocess.run(
        [
            str(python),
            "-I",
            "-c",
            "import shop_git, shop_addon; print(shop_git.value, shop_addon.value)",
        ],
        capture_output=True,
        text=True,
    )
    assert installed.returncode == 0 and installed.stdout.strip() == "git extra"
    state = json.loads(
        (tool_dir.parent / f".{tool_dir.name}-stackemic-apps" / "shop.json").read_text()
    )
    assert state["locked_requirements"] and Path(state["locked_requirements"]).is_file()
    assert len(state["local_wheels"]) == 1
    previous = Path(state["locked_requirements"])
    (git_source / "src" / "shop_git" / "__init__.py").write_text('value = "git2"\n')
    subprocess.run(["git", "-C", str(git_source), "add", "."], check=True)
    subprocess.run(
        [
            "git",
            "-C",
            str(git_source),
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.invalid",
            "commit",
            "-qm",
            "updated",
        ],
        check=True,
    )
    next_revision = subprocess.check_output(
        ["git", "-C", str(git_source), "rev-parse", "HEAD"], text=True
    ).strip()
    manifest.write_text(
        manifest.read_text()
        .replace('version = "0.1.0"', 'version = "0.1.1"')
        .replace(revision, next_revision)
    )
    (project / "mcp.py").write_text("mcp = object()\n")
    env = {
        **os.environ,
        "UV_TOOL_DIR": str(tool_dir),
        "UV_TOOL_BIN_DIR": str(tmp_path / "bin"),
        "UV_NO_PROGRESS": "1",
    }
    restored = subprocess.run(
        [
            str(ROOT / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")),
            "-I",
            "-m",
            "stackemic.tooling.cli",
            "tool",
            "upgrade",
            "shop",
        ],
        env=env,
        capture_output=True,
        text=True,
        timeout=240,
    )
    assert restored.returncode != 0 and "previous wheel restored" in restored.stderr
    checked = subprocess.run(
        [str(python), "-I", "-c", "import shop_git; print(shop_git.value)"],
        capture_output=True,
        text=True,
    )
    assert checked.returncode == 0 and checked.stdout.strip() == "git"
    assert previous.is_file()


def _project_with_extra(tmp_path: Path, wheels: Path) -> Path:
    project = _project(tmp_path, wheels)
    support = tmp_path / "heavy-support"
    (support / "src" / "heavy_support").mkdir(parents=True)
    (support / "src" / "heavy_support" / "__init__.py").write_text("value = 1\n")
    (support / "pyproject.toml").write_text(
        '[build-system]\nrequires = ["hatchling"]\nbuild-backend = "hatchling.build"\n'
        '[project]\nname = "heavy-support"\nversion = "0.2.0"\n'
    )
    manifest = project / "pyproject.toml"
    section = '[project.entry-points."stackemic.apps"]'
    manifest.write_text(
        manifest.read_text().replace(
            section,
            f'[project.optional-dependencies]\nheavy = ["heavy-support>=0.2,<0.3"]\n\n{section}',
            1,
        )
        + '\n[tool.uv.sources]\nheavy-support = { path = "../heavy-support" }\n'
    )
    return project


def test_tool_extra_installs_and_survives_upgrade(tmp_path: Path, local_wheels: Path) -> None:
    project = _project_with_extra(tmp_path, local_wheels)
    manifest = project / "pyproject.toml"
    tool_dir, bin_dir = tmp_path / "tools", tmp_path / "bin"
    neutral = tmp_path / "neutral"
    neutral.mkdir(exist_ok=True)
    env = {
        **os.environ,
        "UV_TOOL_DIR": str(tool_dir),
        "UV_TOOL_BIN_DIR": str(bin_dir),
        "UV_NO_PROGRESS": "1",
    }

    def tool(*arguments: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [
                str(ROOT / ".venv" / "bin" / "python"),
                "-I",
                "-m",
                "stackemic.tooling.cli",
                "tool",
                *arguments,
            ],
            cwd=neutral,
            env=env,
            capture_output=True,
            text=True,
            timeout=240,
        )

    def imports_support() -> bool:
        return (
            subprocess.run(
                [str(tool_dir / "shop" / "bin" / "python"), "-I", "-c", "import heavy_support"],
                capture_output=True,
            ).returncode
            == 0
        )

    unknown = tool("install", str(project), "--extra", "missing")
    assert unknown.returncode != 0
    assert "declares no extra missing" in unknown.stderr
    assert not (tool_dir / "shop").exists()

    installed = tool("install", str(project), "--extra", "heavy")
    assert installed.returncode == 0, installed.stderr[-1600:]
    assert imports_support()
    state_path = tool_dir.parent / f".{tool_dir.name}-stackemic-apps" / "shop.json"
    assert json.loads(state_path.read_text())["extras"] == ["heavy"]

    surface = tool("mcp", "install", str(project))
    assert surface.returncode == 0, surface.stderr[-1600:]
    assert json.loads(state_path.read_text())["extras"] == ["heavy"]

    manifest.write_text(manifest.read_text().replace('version = "0.1.0"', 'version = "0.1.1"', 1))
    upgraded = tool("upgrade", "shop")
    assert upgraded.returncode == 0, upgraded.stderr[-1600:]
    assert imports_support()
    state = json.loads(state_path.read_text())
    assert (state["version"], state["extras"]) == ("0.1.1", ["heavy"])


def test_project_without_the_extra_stays_light(tmp_path: Path, local_wheels: Path) -> None:
    project = _project_with_extra(tmp_path, local_wheels)
    result, tool_dir, _ = _toolbox(project, tmp_path, "mcp", "install")

    assert result.returncode == 0, result.stderr[-1600:]
    imported = subprocess.run(
        [str(tool_dir / "shop" / "bin" / "python"), "-I", "-c", "import heavy_support"],
        capture_output=True,
    )
    assert imported.returncode != 0
    state = json.loads(
        (tool_dir.parent / f".{tool_dir.name}-stackemic-apps" / "shop.json").read_text()
    )
    assert state["extras"] == []


def test_src_layout_project_installs_and_upgrades(tmp_path: Path, local_wheels: Path) -> None:
    project = _project(tmp_path, local_wheels, layout="src")
    assert (project / "src" / "shop" / "domains" / "items" / "stack.py").is_file()
    manifest = project / "pyproject.toml"
    tool_dir, bin_dir = tmp_path / "tools", tmp_path / "bin"
    neutral = tmp_path / "neutral"
    neutral.mkdir(exist_ok=True)
    env = {
        **os.environ,
        "UV_TOOL_DIR": str(tool_dir),
        "UV_TOOL_BIN_DIR": str(bin_dir),
        "UV_NO_PROGRESS": "1",
    }

    def tool(*arguments: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [
                str(ROOT / ".venv" / "bin" / "python"),
                "-I",
                "-m",
                "stackemic.tooling.cli",
                "tool",
                *arguments,
            ],
            cwd=neutral,
            env=env,
            capture_output=True,
            text=True,
            timeout=240,
        )

    installed = tool("install", str(project))
    assert installed.returncode == 0, installed.stderr[-1400:]
    assert (bin_dir / "shop").is_file()

    code = (
        "import importlib.util as u, shop.domains.items.stack; "
        "print(u.find_spec('app') is None, u.find_spec('cli') is None)"
    )
    private = subprocess.run(
        [str(tool_dir / "shop" / "bin" / "python"), "-I", "-c", code],
        cwd=neutral,
        capture_output=True,
        text=True,
    )
    assert private.returncode == 0, private.stderr[-1400:]
    assert private.stdout.strip() == "True True"

    manifest.write_text(manifest.read_text().replace('version = "0.1.0"', 'version = "0.1.1"', 1))
    upgraded = tool("upgrade", "shop")
    assert upgraded.returncode == 0, upgraded.stderr[-1400:]
    assert "0.1.1" in tool("list").stdout


@pytest.mark.parametrize("legacy_metadata", [False, True])
def test_shared_tool_lifecycle_without_client_configuration(
    tmp_path: Path,
    local_wheels: Path,
    legacy_metadata: bool,
) -> None:
    project = _project(tmp_path, local_wheels)
    tool_dir, bin_dir = tmp_path / "tools", tmp_path / "bin"
    env = {
        **os.environ,
        "UV_TOOL_DIR": str(tool_dir),
        "UV_TOOL_BIN_DIR": str(bin_dir),
        "UV_NO_PROGRESS": "1",
    }
    python = str(ROOT / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python"))

    def tool(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [python, "-I", "-m", "stackemic.tooling.cli", "tool", *args],
            env=env,
            capture_output=True,
            text=True,
            timeout=240,
        )

    planned = tool("plan", str(project))
    assert planned.returncode == 0, planned.stderr[-1400:]
    summary = json.loads(planned.stdout)
    assert set(summary["scripts"]) == {"shop", "shop-mcp", "shop-serve"}
    assert {item["interface"] for item in summary["surfaces"]} == {"cli", "mcp", "http"}
    assert not (tool_dir / "shop").exists()
    bin_dir.mkdir(exist_ok=True)
    unrelated = bin_dir / "unrelated-tool"
    unrelated.write_text("do not remove")
    installed = tool("install", str(project))
    assert installed.returncode == 0, installed.stderr[-1400:]
    uv_list = subprocess.run(["uv", "tool", "list"], env=env, capture_output=True, text=True)
    assert uv_list.returncode == 0, uv_list.stderr
    assert "shop" in uv_list.stdout
    assert not (tool_dir / ".stackemic-apps").exists()
    assert (tool_dir.parent / f".{tool_dir.name}-stackemic-apps" / "shop.json").is_file()
    assert (bin_dir / "shop-serve").is_file()
    cli_check = tool("cli", "install", str(project))
    assert cli_check.returncode == 0, cli_check.stderr[-1400:]
    if legacy_metadata:
        current = tool_dir.parent / f".{tool_dir.name}-stackemic-apps"
        legacy = tool_dir / ".stackemic-apps"
        record_file = current / "shop.json"
        record_file.write_text(record_file.read_text().replace(str(current), str(legacy)))
        current.rename(legacy)
        broken_list = subprocess.run(
            ["uv", "tool", "list"], env=env, capture_output=True, text=True
        )
        # uv lists the legacy directory as an invalid tool and warns; it does not fail.
        assert broken_list.returncode == 0, broken_list.stderr
        assert "shop" in broken_list.stdout
        assert ".stackemic-apps" in broken_list.stderr
        assert "invalid package name" in broken_list.stderr
    listed = tool("list")
    assert listed.returncode == 0, listed.stderr[-1400:]
    assert "shop" in listed.stdout
    assert "cli:" in listed.stdout and "mcp:" in listed.stdout
    assert not (tool_dir / ".stackemic-apps").exists()
    repaired_list = subprocess.run(["uv", "tool", "list"], env=env, capture_output=True, text=True)
    assert repaired_list.returncode == 0, repaired_list.stderr
    examined = tool("doctor", "shop")
    assert examined.returncode == 0, examined.stderr[-1400:]
    assert subprocess.run(["uv", "tool", "list"], env=env, capture_output=True).returncode == 0
    projected = tool("http", "routes", "shop")
    assert projected.returncode == 0, projected.stderr[-1400:]
    assert any(item["path"] for item in json.loads(projected.stdout))
    server = next(item["name"] for item in summary["surfaces"] if item["interface"] == "mcp")
    named = tool("mcp", "servers", "shop")
    assert named.returncode == 0, named.stderr[-1400:]
    assert server in named.stdout.splitlines()
    # The generated server is closed by default and has no credential yet.
    config = subprocess.run(
        [python, "-I", "-m", "stackemic.tooling.cli", "mcp", "config", "shop", "--host", "claude"],
        env=env,
        capture_output=True,
        text=True,
        timeout=240,
    )
    assert config.returncode == 0, config.stderr[-1400:]
    (entry,) = json.loads(config.stdout)["mcpServers"].values()
    assert entry["command"] == str(bin_dir / "shop-mcp")
    assert "stackemic mcp setup shop" in config.stderr
    upgraded = tool("upgrade", "shop")
    assert upgraded.returncode == 0, upgraded.stderr[-1400:]
    assert subprocess.run(["uv", "tool", "list"], env=env, capture_output=True).returncode == 0
    removed = tool("uninstall", "shop")
    assert removed.returncode == 0, removed.stderr[-1400:]
    assert not (tool_dir / "shop").exists()
    assert not (bin_dir / "shop-mcp").exists()
    assert unrelated.read_text() == "do not remove"
    assert "shop" not in tool("list").stdout
    assert subprocess.run(["uv", "tool", "list"], env=env, capture_output=True).returncode == 0


def test_swagger_url_reads_installed_adapter_without_starting_server(
    tmp_path: Path,
    local_wheels: Path,
) -> None:
    project = _project(tmp_path, local_wheels, swagger=True)
    installed, tool_dir, bin_dir = _toolbox(project, tmp_path, "mcp", "install")
    assert installed.returncode == 0, installed.stderr[-1400:]
    env = {**os.environ, "UV_TOOL_DIR": str(tool_dir), "UV_TOOL_BIN_DIR": str(bin_dir)}
    url = subprocess.run(
        [
            str(ROOT / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")),
            "-I",
            "-m",
            "stackemic.tooling.cli",
            "tool",
            "swagger",
            "url",
            "shop",
        ],
        env=env,
        capture_output=True,
        text=True,
        timeout=90,
    )
    assert url.returncode == 0, url.stderr[-1400:]
    assert url.stdout.strip().endswith("/_stackemic/swagger")


def test_failed_upgrade_restores_verified_installed_app(tmp_path: Path, local_wheels: Path) -> None:
    project = _project(tmp_path, local_wheels)
    tool_dir, bin_dir = tmp_path / "tools", tmp_path / "bin"
    env = {
        **os.environ,
        "UV_TOOL_DIR": str(tool_dir),
        "UV_TOOL_BIN_DIR": str(bin_dir),
        "UV_NO_PROGRESS": "1",
    }
    python = str(ROOT / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python"))

    def tool(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [python, "-I", "-m", "stackemic.tooling.cli", "tool", *args],
            env=env,
            capture_output=True,
            text=True,
            timeout=240,
        )

    installed = tool("install", str(project))
    assert installed.returncode == 0, installed.stderr[-1400:]
    manifest = project / "pyproject.toml"
    manifest.write_text(manifest.read_text().replace('version = "0.1.0"', 'version = "0.1.1"'))
    (project / "mcp.py").write_text("mcp = object()\n")
    upgraded = tool("upgrade", "shop")
    assert upgraded.returncode != 0
    assert "previous wheel restored" in upgraded.stderr
    verified = tool("doctor", "shop")
    assert verified.returncode == 0, verified.stderr[-1400:]
    assert (bin_dir / "shop-mcp").is_file()
    assert "0.1.0" in tool("list").stdout


def test_upgrade_stops_when_installed_probe_protocol_differs(
    tmp_path: Path, local_wheels: Path
) -> None:
    project = _project(tmp_path, local_wheels)
    tool_dir, bin_dir = tmp_path / "tools", tmp_path / "bin"
    env = {
        **os.environ,
        "UV_TOOL_DIR": str(tool_dir),
        "UV_TOOL_BIN_DIR": str(bin_dir),
        "UV_NO_PROGRESS": "1",
    }
    python = str(ROOT / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python"))

    def tool(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [python, "-I", "-m", "stackemic.tooling.cli", "tool", *args],
            env=env,
            capture_output=True,
            text=True,
            timeout=240,
        )

    installed = tool("install", str(project))
    assert installed.returncode == 0, installed.stderr[-1400:]
    # The installed tool keeps the probe of the Stackemic version it was built with.
    installed_probe = next((tool_dir / "shop").rglob("stackemic/tooling/toolbox/probe.py"))
    # uv links installed files from its shared cache; replace the file instead of writing
    # through the link, or every later install in this cache gets the broken probe.
    installed_probe.unlink()
    installed_probe.write_text(
        "import sys\n"
        "print('Probe requires exact wheel and export identities.', file=sys.stderr)\n"
        "raise SystemExit(2)\n"
    )
    manifest = project / "pyproject.toml"
    manifest.write_text(manifest.read_text().replace('version = "0.1.0"', 'version = "0.1.1"'))

    upgraded = tool("upgrade", "shop")
    assert upgraded.returncode != 0
    assert "probe protocol" in upgraded.stderr, upgraded.stderr[-1400:]
    assert "stackemic tool uninstall shop" in upgraded.stderr
    assert "probe unavailable" not in upgraded.stderr
    assert "0.1.0" in tool("list").stdout


@pytest.mark.parametrize("command", [("cli", "install"), ("mcp", "install")])
def test_generated_default_export_installs_one_tool(
    tmp_path: Path,
    local_wheels: Path,
    command: tuple[str, str],
) -> None:
    project = _project(tmp_path, local_wheels)
    result, tool_dir, bin_dir = _toolbox(project, tmp_path, *command)
    assert result.returncode == 0, result.stderr[-1400:]
    assert (tool_dir / "shop").is_dir()
    for name in ("shop", "shop-mcp", "shop-serve"):
        assert (bin_dir / name).is_file()
    env = {**os.environ, "UV_TOOL_DIR": str(tool_dir), "UV_TOOL_BIN_DIR": str(bin_dir)}
    # Exercise both real launcher files without starting an application runtime.
    cli = subprocess.run(
        [str(bin_dir / "shop"), "--app"], env=env, capture_output=True, text=True, timeout=30
    )
    assert cli.returncode == 1 and "--app requires a value" in cli.stderr
    mcp = subprocess.run(
        [str(bin_dir / "shop-mcp"), "--help"], env=env, capture_output=True, text=True, timeout=30
    )
    assert mcp.returncode == 0 and "--server" in mcp.stdout
    version = subprocess.run(
        [
            str(tool_dir / "shop" / "bin/python"),
            "-I",
            "-c",
            "from importlib.metadata import version; print(version('shop'))",
        ],
        capture_output=True,
        text=True,
        env=env,
        timeout=30,
    )
    assert version.returncode == 0, version.stderr
    assert version.stdout.strip() == "0.1.0"


def test_named_export_uses_registered_surface_not_attribute(
    tmp_path: Path,
    local_wheels: Path,
) -> None:
    project = _project(tmp_path, local_wheels, named=True)
    env = {
        **os.environ,
        "UV_TOOL_DIR": str(tmp_path / "tools"),
        "UV_TOOL_BIN_DIR": str(tmp_path / "bin"),
        "UV_NO_PROGRESS": "1",
    }
    planned = subprocess.run(
        [
            str(ROOT / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")),
            "-I",
            "-m",
            "stackemic.tooling.cli",
            "tool",
            "plan",
            str(project),
        ],
        env=env,
        capture_output=True,
        text=True,
        timeout=240,
    )
    assert planned.returncode == 0, planned.stderr[-1400:]
    assert {
        item["name"]
        for item in json.loads(planned.stdout)["surfaces"]
        if item["interface"] == "mcp"
    } == {"support"}
    result, tool_dir, _ = _toolbox(project, tmp_path, "mcp", "install", "--server", "support")
    assert result.returncode == 0, result.stderr[-1400:]
    assert (tool_dir / "shop").is_dir()


def test_multiple_exports_require_public_name_before_install(
    tmp_path: Path, local_wheels: Path
) -> None:
    project = _project(tmp_path, local_wheels, multiple=True)
    missing, tool_dir, _ = _toolbox(project, tmp_path, "mcp", "install")
    assert missing.returncode != 0
    assert "Ambiguous" in missing.stderr
    assert not (tool_dir / "shop").exists()
    installed, tool_dir, _ = _toolbox(project, tmp_path, "mcp", "install", "--server", "support")
    assert installed.returncode == 0, installed.stderr[-1400:]
    assert (tool_dir / "shop").is_dir()


def test_wrong_named_surface_cleans_up_fresh_install(tmp_path: Path, local_wheels: Path) -> None:
    project = _project(tmp_path, local_wheels, named=True)
    result, tool_dir, bin_dir = _toolbox(project, tmp_path, "mcp", "install", "--server", "absent")
    assert result.returncode != 0
    assert "probe failed" in result.stderr.lower()
    assert not (tool_dir / "shop").exists()
    assert not (bin_dir / "shop-mcp").exists()


def test_installed_version_and_payload_must_match_built_wheel(
    tmp_path: Path, local_wheels: Path
) -> None:
    project = _project(tmp_path, local_wheels)
    result, tool_dir, _ = _toolbox(project, tmp_path, "mcp", "install")
    assert result.returncode == 0, result.stderr[-1400:]
    python = tool_dir / "shop" / "bin/python"
    with tempfile.TemporaryDirectory() as wheel_dir:
        build = subprocess.run(
            ["uv", "build", "--wheel", "--out-dir", wheel_dir, str(project)],
            capture_output=True,
            text=True,
            timeout=120,
        )
        assert build.returncode == 0, build.stderr[-1200:]
        plan = plan_install(next(Path(wheel_dir).glob("*.whl")), "mcp")
        verify_installed(plan, installed_python=python)
        with pytest.raises(RuntimeError, match="probe failed"):
            verify_installed(replace(plan, version="9.9.9"), installed_python=python)
        private_file = (
            next((tool_dir / "shop" / "lib").glob("python*/site-packages"))
            / "_stackemic_applications"
            / application_payload_key("shop", "shop")
            / "mcp.py"
        )
        original = private_file.read_text()
        private_file.write_text(original + "\n# corrupted installed payload\n")
        with pytest.raises(RuntimeError, match="probe failed"):
            verify_installed(plan, installed_python=python)
        private_file.write_text(original)
        (private_file.parent / "extra.py").write_text("# undeclared payload\n")
        with pytest.raises(RuntimeError, match="probe failed"):
            verify_installed(plan, installed_python=python)


def test_collision_prevents_all_script_installation(tmp_path: Path, local_wheels: Path) -> None:
    project = _project(tmp_path, local_wheels)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    collision = bin_dir / "shop-serve"
    collision.write_text("existing tool")
    result, tool_dir, _ = _toolbox(project, tmp_path, "mcp", "install")
    assert result.returncode != 0
    assert "shop-serve" in result.stderr
    assert collision.read_text() == "existing tool"
    assert not (tool_dir / "shop").exists()


def test_failed_installed_probe_removes_only_new_tool(tmp_path: Path, local_wheels: Path) -> None:
    project = _project(tmp_path, local_wheels, broken=True)
    result, tool_dir, bin_dir = _toolbox(project, tmp_path, "mcp", "install")
    assert result.returncode != 0
    assert "probe failed" in result.stderr.lower()
    assert not (tool_dir / "shop").exists()
    assert not (bin_dir / "shop-mcp").exists()
