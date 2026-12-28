"""Installed MCP launchers stay a thin handoff to the native relay."""

from __future__ import annotations

import json
import subprocess
import sys
import sysconfig
from pathlib import Path

import pytest

from packages.adapters.fastmcp.tests._relay_harness import (
    RelayHarness,
    handshake,
    resolution,
    serve,
    standard,
)
from packages.adapters.fastmcp.tests.test_fastmcp_relay import (
    close_relay_pipes,  # noqa: F401
)

# Packages that belong to the application runtime or to an MCP server, never to
# the launcher that only hands the session to the native relay.
_FORBIDDEN_TOP_LEVEL = {
    "anyio",
    "fastmcp",
    "httpx",
    "mcp",
    "pydantic",
    "pydantic_settings",
    "rich",
    "sqlalchemy",
    "starlette",
    "uvicorn",
}
_FORBIDDEN_STACKEMIC = (
    "stackemic.schema",
    "stackemic.core.session",
    "stackemic.core.models",
    "stackemic.core.stacks",
    "stackemic.adapters.sdk.adapter",
    "stackemic.adapters.fastmcp.adapter",
    "stackemic.adapters.fastmcp.runtime",
)
# What the import adds to the interpreter. The interpreter alone differs by 12 MB between
# machines, because each kernel keeps a different part of its program file in memory.
_MAX_LAUNCHER_GROWTH_MB = 19.0 if sysconfig.get_config_var("Py_GIL_DISABLED") == 1 else 15.0
_MAX_RELAY_RSS_MB = 12.0

# On Linux, ``ru_maxrss`` of a forked child starts from the peak of its parent, so a
# pytest parent that already loaded large packages would inflate the probe. The
# process's own ``VmHWM`` counts only the probe's memory.
_PROBE = """
import json, pathlib, sys

def peak_mb():
    status = pathlib.Path("/proc/self/status")
    if status.exists():
        lines = status.read_text(encoding="utf-8").splitlines()
        return next(int(line.split()[1]) for line in lines if line.startswith("VmHWM:")) / 1024
    if sys.platform == "win32":
        return 0.0
    import resource
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return rss / (1024 * 1024) if sys.platform == "darwin" else rss / 1024

before = peak_mb()
import stackemic.adapters.fastmcp.launcher
growth = peak_mb() - before
print(json.dumps({"modules": sorted(sys.modules), "growth_mb": growth}))
"""


def _probe_launcher_import() -> dict[str, object]:
    completed = subprocess.run(
        [sys.executable, "-c", _PROBE],
        check=True,
        capture_output=True,
        text=True,
    )
    return json.loads(completed.stdout.strip().splitlines()[-1])


def test_launcher_import_loads_no_runtime_or_mcp_server_stack() -> None:
    probe = _probe_launcher_import()
    modules = list(probe["modules"])

    heavy = sorted({name.split(".")[0] for name in modules} & _FORBIDDEN_TOP_LEVEL)
    stackemic_runtime = sorted(
        name
        for name in modules
        if any(name == prefix or name.startswith(f"{prefix}.") for prefix in _FORBIDDEN_STACKEMIC)
    )

    assert heavy == []
    assert stackemic_runtime == []


@pytest.mark.skipif(sys.platform == "win32", reason="reads the peak memory of a POSIX process")
def test_launcher_import_stays_within_memory_budget() -> None:
    probe = _probe_launcher_import()

    assert float(probe["growth_mb"]) < _MAX_LAUNCHER_GROWTH_MB


@pytest.mark.skipif(sys.platform != "linux", reason="reads VmHWM from /proc")
def test_relay_session_stays_within_memory_budget(tmp_path: Path) -> None:
    with serve(standard) as runtime:
        harness = RelayHarness(tmp_path, [resolution(runtime.target())])
        handshake(harness)
        harness.send({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        assert harness.receive()["id"] == 1

        status = Path(f"/proc/{harness.pid}/status").read_text(encoding="utf-8")
        peak_kb = next(
            int(line.split()[1]) for line in status.splitlines() if line.startswith("VmHWM:")
        )
        assert harness.close() == 0

    assert peak_kb / 1024 < _MAX_RELAY_RSS_MB
