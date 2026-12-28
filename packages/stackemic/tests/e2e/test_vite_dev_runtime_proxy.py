from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from tools.optional_test_requirements import built_client_file

pytestmark = pytest.mark.e2e

_WORKSPACE_ROOT = Path(__file__).resolve().parents[4]
_TYPESCRIPT_ROOT = _WORKSPACE_ROOT / "packages" / "clients" / "typescript"
_VITE_PLUGIN = _TYPESCRIPT_ROOT / "dist" / "vite.js"
_VITE = _TYPESCRIPT_ROOT / "node_modules" / "vite" / "dist" / "node" / "index.js"
_PROJECT_KEY = "vite-proxy-e2e"

# The backend runs in its own process, as `tracker-serve` would: the harness
# serves the dev app in a thread, waits for its runtime record, then runs the
# Vite check as a bounded child process.
_HARNESS = """
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import uvicorn
from stackemic import BaseModel, Session, Stack, Stackemic
from stackemic.adapters.starlette import StarletteAdapter
from stackemic.databases import SQLite
from stackemic.schema import Integer, Mapped, String, mapped_column


class Task(Stack(BaseModel)):
    __tablename__ = "tasks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    title: Mapped[str] = mapped_column(String(200), nullable=False)

    def get(self) -> list[Task]:
        return Session.query(Task).order_by(Task.id).all()


api = Stackemic(
    "{project_key}",
    stacks=[Task],
    database=SQLite(),
    prefix="/api",
    mode="dev",
    schema_management={{"mode": "bootstrap"}},
    adapters=[StarletteAdapter()],
    policy_defaults={{"auth": {{"enabled": False, "required": False}}}},
)

with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
server = uvicorn.Server(uvicorn.Config(api.app, host="127.0.0.1", port=port, log_level="error"))
thread = threading.Thread(target=server.run, daemon=True)
thread.start()
try:
    runtimes = Path(os.environ["STACKEMIC_RUNTIME_REGISTRY_DIR"])
    record = None
    deadline = time.monotonic() + 30
    while record is None and time.monotonic() < deadline:
        for path in runtimes.glob("*.json"):
            candidate = json.loads(path.read_text(encoding="utf-8"))
            if candidate.get("pid") == os.getpid():
                record = candidate
        time.sleep(0.1)
    frontend = subprocess.run(
        ["node", "check.mjs"],
        cwd=sys.argv[1],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    print(json.dumps({{
        "port": port,
        "record_origin": record and record["origin"],
        "returncode": frontend.returncode,
        "stdout": frontend.stdout,
        "stderr": frontend.stderr,
    }}))
finally:
    server.should_exit = True
    thread.join(timeout=10)
"""

_FRONTEND = """
import {{ pathToFileURL }} from 'node:url'

const {{ createServer }} = await import(pathToFileURL({vite}).href)
const {{ stackemic }} = await import(pathToFileURL({plugin}).href)

const server = await createServer({{
  root: process.cwd(),
  configFile: false,
  logLevel: 'silent',
  cacheDir: 'vite-cache',
  plugins: [stackemic({{ projectKey: {project_key}, verbose: false }})],
  server: {{ host: '127.0.0.1', port: 0, hmr: false }},
}})
await server.listen()
try {{
  const {{ port }} = server.httpServer.address()
  const response = await fetch(`http://127.0.0.1:${{port}}/api/tasks`)
  console.log(JSON.stringify({{ status: response.status, body: await response.json() }}))
}} finally {{
  await server.close()
}}
"""


def test_vite_dev_server_reaches_dev_backend_with_only_the_project_key(tmp_path: Path) -> None:
    if not shutil.which("node"):
        raise AssertionError("Node.js is required for the Vite dev proxy E2E test")
    built_client_file(_VITE_PLUGIN)
    built_client_file(_VITE)

    env = {
        **os.environ,
        "STACKEMIC_CACHE_DIR": str(tmp_path / "cache"),
        "STACKEMIC_RUNTIME_REGISTRY_DIR": str(tmp_path / "registry"),
    }
    env.pop("STACKEMIC_DEVTOOLS_ORIGIN", None)
    backend_dir = tmp_path / "backend"
    backend_dir.mkdir()
    (backend_dir / "harness.py").write_text(
        _HARNESS.format(project_key=_PROJECT_KEY), encoding="utf-8"
    )
    frontend_dir = tmp_path / "frontend"
    frontend_dir.mkdir()
    (frontend_dir / "index.html").write_text(
        "<!doctype html><title>tracker</title>", encoding="utf-8"
    )
    (frontend_dir / "check.mjs").write_text(
        _FRONTEND.format(
            vite=json.dumps(str(_VITE)),
            plugin=json.dumps(str(_VITE_PLUGIN)),
            project_key=json.dumps(_PROJECT_KEY),
        ),
        encoding="utf-8",
    )

    harness = subprocess.run(
        [sys.executable, "harness.py", str(frontend_dir)],
        cwd=backend_dir,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )

    assert harness.returncode == 0, harness.stderr or harness.stdout
    result = json.loads(harness.stdout.strip().splitlines()[-1])
    assert result["record_origin"] == f"http://127.0.0.1:{result['port']}"
    assert result["returncode"] == 0, result["stderr"] or result["stdout"]
    assert json.loads(result["stdout"].strip().splitlines()[-1]) == {"status": 200, "body": []}
