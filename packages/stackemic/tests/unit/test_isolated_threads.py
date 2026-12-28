"""Stackemic threads start in an empty context, on every Python build."""

from __future__ import annotations

import ast
import subprocess
import sys
from pathlib import Path

import pytest

_PACKAGES = Path(__file__).resolve().parents[3]
_HELPER = _PACKAGES / "stackemic" / "src" / "stackemic" / "_threads.py"

_WORKER_PROBE = """
from contextvars import ContextVar

import anyio

from stackemic.runtime.serve.execution.sync_worker import SyncWorkerRegistry

VALUE = ContextVar("value", default="default")


async def main():
    VALUE.set("caller")
    workers = SyncWorkerRegistry(limit=1)
    print(await workers.run(VALUE.get, timeout=10, cancel=lambda reason: True, operation="probe"))


anyio.run(main)
"""


@pytest.mark.skipif(sys.version_info < (3, 14), reason="threads inherit context from 3.14")
def test_sync_worker_does_not_inherit_the_caller_context() -> None:
    result = subprocess.run(
        [sys.executable, "-X", "thread_inherit_context=1", "-c", _WORKER_PROBE],
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )
    assert result.stdout.strip() == "default"


def _thread_calls(path: Path) -> list[int]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    imported = {
        alias.asname or alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.module == "threading"
        for alias in node.names
        if alias.name == "Thread"
    }
    return [
        node.lineno
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and (
            ast.unparse(node.func) == "threading.Thread"
            or (isinstance(node.func, ast.Name) and node.func.id in imported)
        )
    ]


def test_only_the_thread_helper_creates_threads() -> None:
    sources = [
        path
        for path in _PACKAGES.rglob("*.py")
        if "src" in (parts := path.relative_to(_PACKAGES).parts)
        and not {"tests", "node_modules"} & set(parts)
        and path != _HELPER
    ]
    assert sources
    calls = [
        f"{path.relative_to(_PACKAGES)}:{line}" for path in sources for line in _thread_calls(path)
    ]
    assert calls == []
