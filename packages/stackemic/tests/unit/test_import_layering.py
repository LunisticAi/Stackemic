"""Every import contract of the project is kept."""

from __future__ import annotations

import re
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[4]
ANSI = re.compile(r"\x1b\[[0-9;]*m")


def _lint_imports() -> str:
    executable = shutil.which("lint-imports", path=str(Path(sys.executable).parent))
    if executable is None:
        pytest.skip("import-linter is not installed in this environment")
    completed = subprocess.run(
        [executable, "--no-cache"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    return ANSI.sub("", completed.stdout + completed.stderr)


def test_every_import_contract_is_kept() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    contracts = [contract["name"] for contract in project["tool"]["importlinter"]["contracts"]]
    report = _lint_imports()

    assert contracts
    for contract in contracts:
        assert re.search(rf"^{re.escape(contract)}\s+KEPT\s*$", report, re.MULTILINE), report


_PACKAGE = ROOT / "packages/stackemic/src/stackemic"


def _imported_modules(path: Path) -> set[str]:
    import ast

    tree = ast.parse(path.read_text(encoding="utf-8"))
    modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            modules.add(node.module)
    return modules


@pytest.mark.parametrize("package", ["vectors", "embeddings"])
def test_vectors_and_embeddings_stay_below_runtime_and_tooling(package: str) -> None:
    # Core imports both packages (Stack class creation attaches the embedded index job), so
    # an import of the runtime or the tooling here, even inside a function, makes core import
    # upward.
    offenders = sorted(
        f"{path.relative_to(_PACKAGE)} -> {module}"
        for path in (_PACKAGE / package).rglob("*.py")
        for module in _imported_modules(path)
        if module.split(".")[:2] in (["stackemic", "runtime"], ["stackemic", "tooling"])
    )
    assert offenders == []
