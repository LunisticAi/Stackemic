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
# A free-threaded interpreter needs about 4.5 MB more for the same modules.
_MAX_LAUNCHER_RSS_MB = 35.0 if sysconfig.get_config_var("Py_GIL_DISABLED") == 1 else 30.0
if sys.platform == "darwin":  # macOS counts about 0.5 MB more for the same modules
    _MAX_LAUNCHER_RSS_MB += 2.0
_MAX_RELAY_RSS_MB = 12.0

# On Linux, ``ru_maxrss`` of a forked child starts from the peak of its parent, so a
# pytest parent that already loaded large packages would inflate the probe. The
# process's own ``VmHWM`` counts only the probe's memory.
_PROBE = """
import json, pathlib, resource, sys
import stackemic.adapters.fastmcp.launcher
status = pathlib.Path("/proc/self/status")
if status.exists():
    peak_kb = next(
        int(line.split()[1])
        for line in status.read_text(encoding="utf-8").splitlines()
        if line.startswith("VmHWM:")
    )
    rss_mb = peak_kb / 1024
else:
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    rss_mb = rss / (1024 * 1024) if sys.platform == "darwin" else rss / 1024
print(json.dumps({"modules": sorted(sys.modules), "rss_mb": rss_mb}))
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


def test_launcher_import_stays_within_memory_budget() -> None:
    probe = _probe_launcher_import()

    assert float(probe["rss_mb"]) < _MAX_LAUNCHER_RSS_MB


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
