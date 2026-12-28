"""``stackemic setup --source`` and ``stackemic uninstall`` with real uv in a sandbox."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import tomllib
from pathlib import Path
from types import SimpleNamespace

import pytest
from stackemic.tooling.cli import main
from stackemic.tooling.setup.state import uv_restore_command

pytestmark = [
    pytest.mark.integration,
    pytest.mark.slow,
    pytest.mark.skipif(shutil.which("uv") is None, reason="uv is required"),
]

REPO = Path(__file__).resolve().parents[4]
# uv creates these in its tool folder at the first tool install and owns them.
UV_HOUSEKEEPING = frozenset({"tools/.gitignore", "tools/.lock"})


def _run(capsys: pytest.CaptureFixture[str], *arguments: str) -> tuple[int, dict]:
    code = main([*arguments, "--yes", "--json"])
    return code, json.loads(capsys.readouterr().out)


def _sandbox_agents(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A home folder where only Codex can be configured, and no agent executable on PATH.

    uv keeps its real cache and Python installs, so the test does not download them again.
    """
    real_cache = subprocess.run(
        ["uv", "cache", "dir"], check=True, capture_output=True, text=True
    ).stdout.strip()
    real_pythons = subprocess.run(
        ["uv", "python", "dir"], check=True, capture_output=True, text=True
    ).stdout.strip()
    monkeypatch.setenv("UV_CACHE_DIR", real_cache)
    monkeypatch.setenv("UV_PYTHON_INSTALL_DIR", real_pythons)
    uv = shutil.which("uv")
    assert uv is not None
    monkeypatch.setenv("PATH", os.pathsep.join([str(Path(uv).parent), "/usr/bin", "/bin"]))
    home = tmp_path / "home"
    (home / ".codex").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    for name, folder in (
        ("XDG_CONFIG_HOME", ".config"),
        ("XDG_DATA_HOME", ".local/share"),
        ("XDG_STATE_HOME", ".local/state"),
    ):
        monkeypatch.setenv(name, str(home / folder))
    return home


def _codex_entry(home: Path) -> dict | None:
    config = home / ".codex" / "config.toml"
    if not config.exists():
        return None
    return tomllib.loads(config.read_text()).get("mcp_servers", {}).get("stackemic-developer")


def _outcomes(payload: dict) -> dict[str, str]:
    return {item["component"]: item["outcome"] for item in payload["results"]}


def _snapshot(*roots: Path) -> dict[str, str]:
    """Every file and link under ``roots``, with its content digest or link target."""
    found: dict[str, str] = {}
    for root in roots:
        for path in sorted(root.rglob("*")) if root.exists() else ():
            key = path.relative_to(root.parent).as_posix()
            if key in UV_HOUSEKEEPING:
                continue
            if path.is_symlink():
                found[key] = f"link:{os.readlink(path)}"
            elif path.is_file():
                found[key] = hashlib.sha256(path.read_bytes()).hexdigest()
    return found


def test_setup_from_checkout_installs_keeps_then_uninstalls(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    tools, bin_dir, cache, data = (tmp_path / name for name in ("tools", "bin", "cache", "data"))
    home = _sandbox_agents(tmp_path, monkeypatch)
    monkeypatch.setenv("UV_TOOL_DIR", str(tools))
    monkeypatch.setenv("UV_TOOL_BIN_DIR", str(bin_dir))
    monkeypatch.setattr("stackemic.tooling.commands.setup._cache_dir", lambda: cache / "setup")
    monkeypatch.setattr(
        "stackemic.tooling.commands.setup._state_path", lambda: data / "setup" / "state.json"
    )
    monkeypatch.setattr(
        "stackemic.tooling.commands.setup._log_path",
        lambda mode: tmp_path / "logs" / f"{mode.value}-test.log",
    )
    subprocess.run(["uv", "tool", "list"], check=True, capture_output=True)
    before = _snapshot(tools, bin_dir, cache, data)
    source = ("--source", str(REPO), "--only", "cli,mcp", "--agents", "codex")

    code, payload = _run(capsys, "setup", *source)
    log = (tmp_path / "logs" / "setup-test.log").read_text()
    assert code == 0, log
    assert _outcomes(payload)["cli"] == "done"
    assert _outcomes(payload)["mcp"] == "done"
    assert payload["state"] == ["cli", "mcp"]
    assert any(bin_dir.glob("stackemic*"))
    assert any(bin_dir.glob("stackemic-mcp*"))
    created = {(row["resource"], row["action"]) for row in payload["agents"]["results"]}
    assert ("mcp:stackemic-developer", "create") in created
    assert ("skill:stackemic-cli", "create") in created
    assert _codex_entry(home) == {"command": str(bin_dir / "stackemic-mcp")}
    assert (home / ".agents" / "skills" / "stackemic-cli" / "SKILL.md").is_file()

    code, payload = _run(capsys, "setup", *source)
    assert code == 0
    assert _outcomes(payload)["cli"] == "kept"
    assert _outcomes(payload)["mcp"] == "kept"
    assert {row["action"] for row in payload["agents"]["plan"]} == {"keep"}

    receipt = tools / "stackemic-core" / "uv-receipt.toml"
    recorded = receipt.read_text()
    restore = uv_restore_command(recorded)
    subprocess.run(restore, check=True, capture_output=True)
    assert receipt.read_text() == recorded, restore

    code, payload = _run(capsys, "uninstall")
    assert code == 0, (tmp_path / "logs" / "uninstall-test.log").read_text()
    assert _outcomes(payload)["cli"] == "done"
    assert _outcomes(payload)["mcp"] == "done"
    assert payload["state"] == []
    assert {row["action"] for row in payload["agents"]["results"]} == {"remove"}
    assert _codex_entry(home) is None
    assert not (home / ".agents" / "skills" / "stackemic-cli").exists()
    assert _snapshot(tools, bin_dir, cache, data) == before
    assert not (tmp_path / "logs" / "setup-test.log").exists()


def test_a_rebuilt_wheel_of_the_same_version_replaces_the_cached_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A checkout build keeps its version number. uv caches a --find-links wheel by name,
    version, and folder, so without --reinstall-package it installs the old code again."""
    from stackemic.tooling.setup.installers import Sources, _find_links

    _sandbox_agents(tmp_path, monkeypatch)
    project = tmp_path / "stalepkg"
    (project / "src" / "stalepkg").mkdir(parents=True)
    (project / "pyproject.toml").write_text(
        '[project]\nname = "stalepkg"\nversion = "0.1.0"\n'
        '[project.scripts]\nstalepkg = "stalepkg:main"\n'
        '[build-system]\nrequires = ["hatchling"]\nbuild-backend = "hatchling.build"\n'
    )
    wheelhouse = tmp_path / "wheelhouse"
    context = SimpleNamespace(sources=Sources(wheelhouse=wheelhouse))
    for build in ("first", "second"):
        (project / "src" / "stalepkg" / "__init__.py").write_text(
            f"def main():\n    print({build!r})\n"
        )
        for old in wheelhouse.glob("*.whl"):
            old.unlink()
        subprocess.run(
            ["uv", "build", "--wheel", "--out-dir", str(wheelhouse), str(project)],
            check=True,
            capture_output=True,
        )
        tools, bin_dir = tmp_path / f"tools-{build}", tmp_path / f"bin-{build}"
        monkeypatch.setenv("UV_TOOL_DIR", str(tools))
        monkeypatch.setenv("UV_TOOL_BIN_DIR", str(bin_dir))
        command = ["uv", "tool", "install", "stalepkg==0.1.0", *_find_links(context)]
        subprocess.run(command, check=True, capture_output=True)
        result = subprocess.run(
            [str(bin_dir / "stalepkg")], check=True, capture_output=True, text=True
        )
        assert result.stdout.strip() == build
