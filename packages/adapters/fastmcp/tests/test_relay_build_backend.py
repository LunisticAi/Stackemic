"""The relay build works on a machine whose `cargo` on PATH cannot run."""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

from tools.optional_test_requirements import require_or_skip

RELAY = Path(__file__).resolve().parents[1] / "relay"

_PROBE = """
import json, shutil, sys
sys.path.insert(0, sys.argv[1])
import relay_build
print(json.dumps({
    "cargo": shutil.which("cargo"),
    "requires": relay_build.get_requires_for_build_wheel(),
}))
"""

pytestmark = pytest.mark.skipif(os.name == "nt", reason="the fake cargo programs are POSIX scripts")


def _cargo(directory: Path, exit_code: int) -> Path:
    directory.mkdir(parents=True)
    program = directory / "cargo"
    program.write_text(f"#!/bin/sh\nexit {exit_code}\n", encoding="utf-8")
    program.chmod(0o755)
    return program


def _probe(path: list[Path], cargo_home: Path) -> dict:
    if importlib.util.find_spec("maturin") is None:
        require_or_skip("maturin is required: run `uv sync --all-packages --all-extras`")
    environment = {
        key: value for key, value in os.environ.items() if key != "MATURIN_NO_INSTALL_RUST"
    }
    environment["PATH"] = os.pathsep.join([*(str(item) for item in path), "/usr/bin", "/bin"])
    environment["CARGO_HOME"] = str(cargo_home)
    result = subprocess.run(
        [sys.executable, "-c", _PROBE, str(RELAY / "build_backend")],
        capture_output=True,
        text=True,
        env=environment,
        cwd=RELAY,
        check=True,
    )
    return json.loads(result.stdout)


def test_the_relay_builds_through_its_in_tree_backend() -> None:
    build = tomllib.loads((RELAY / "pyproject.toml").read_text(encoding="utf-8"))
    system = build["build-system"]

    assert system["build-backend"] == "relay_build"
    assert system["backend-path"] == ["build_backend"]
    assert any(item.startswith("maturin") for item in system["requires"])
    sdist_includes = build["tool"]["maturin"]["include"]
    assert {"path": "build_backend/*.py", "format": "sdist"} in sdist_includes


def test_a_cargo_that_cannot_run_is_ignored_so_maturin_installs_rust(tmp_path: Path) -> None:
    _cargo(tmp_path / "shims", 1)

    probe = _probe([tmp_path / "shims"], tmp_path / "no-cargo-home")

    assert probe["cargo"] is None
    assert "puccinialin" in probe["requires"]


def test_a_working_cargo_after_a_broken_one_is_used(tmp_path: Path) -> None:
    _cargo(tmp_path / "shims", 1)
    working = _cargo(tmp_path / "rustup", 0)

    probe = _probe([tmp_path / "shims", tmp_path / "rustup"], tmp_path / "no-cargo-home")

    assert probe["cargo"] == str(working)
    assert "puccinialin" not in probe["requires"]


def test_a_working_cargo_is_kept(tmp_path: Path) -> None:
    working = _cargo(tmp_path / "rustup", 0)

    probe = _probe([tmp_path / "rustup"], tmp_path / "no-cargo-home")

    assert probe["cargo"] == str(working)
    assert "puccinialin" not in probe["requires"]


def test_the_cargo_of_cargo_home_replaces_a_broken_one(tmp_path: Path) -> None:
    _cargo(tmp_path / "shims", 1)
    working = _cargo(tmp_path / "cargo-home" / "bin", 0)

    probe = _probe([tmp_path / "shims"], tmp_path / "cargo-home")

    assert probe["cargo"] == str(working)
    assert "puccinialin" not in probe["requires"]
