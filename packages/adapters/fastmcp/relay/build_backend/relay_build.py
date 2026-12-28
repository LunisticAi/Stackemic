"""PEP 517 backend of the relay: maturin, with a `cargo` that can run.

maturin installs a temporary Rust toolchain only when no `cargo` is on PATH. A
version-manager shim with no Rust version selected (for example the mise shim)
or a rustup proxy with no toolchain is a `cargo` that cannot run, and the build
then fails. Before maturin starts, this module puts a `cargo` that runs first on
PATH (from a later PATH entry or from `$CARGO_HOME/bin`). When there is none, it
removes the `cargo` that cannot run from PATH, so that maturin installs Rust.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path


def _runs(cargo: str) -> bool:
    try:
        completed = subprocess.run(
            [cargo, "--version"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=600,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return completed.returncode == 0


def _cargo_home_bin() -> str:
    cargo_home = os.environ.get("CARGO_HOME") or str(Path.home() / ".cargo")
    return str(Path(cargo_home) / "bin")


def _use_a_cargo_that_runs() -> None:
    entries = [entry for entry in os.environ.get("PATH", "").split(os.pathsep) if entry]
    first = shutil.which("cargo")
    if first is None or _runs(first):
        return
    broken: set[str] = set()
    for directory in [*entries, _cargo_home_bin()]:
        cargo = shutil.which("cargo", path=directory)
        if cargo is None:
            continue
        if _runs(cargo):
            os.environ["PATH"] = os.pathsep.join([directory, *entries])
            return
        broken.add(directory)
    os.environ["PATH"] = os.pathsep.join(entry for entry in entries if entry not in broken)


_use_a_cargo_that_runs()

from maturin import (  # type: ignore[import-untyped]  # noqa: E402
    build_editable,
    build_sdist,
    build_wheel,
    get_requires_for_build_editable,
    get_requires_for_build_sdist,
    get_requires_for_build_wheel,
    prepare_metadata_for_build_wheel,
)

__all__ = [
    "build_editable",
    "build_sdist",
    "build_wheel",
    "get_requires_for_build_editable",
    "get_requires_for_build_sdist",
    "get_requires_for_build_wheel",
    "prepare_metadata_for_build_wheel",
]
