"""End-to-end checks of the client startup wait.

Each test runs a real backend process, the real Python or TypeScript client, and,
for the browser path, the real Vite dev proxy. A backend that starts after the
client must not fail the first request, must not run a mutation twice, and a
backend that never becomes ready must end the wait with the startup timeout.
"""

from __future__ import annotations

import importlib
import json
import os
import queue
import shutil
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
from stackemic.client import (
    StackemicClientOptions,
    StackemicHttpError,
    StackemicNetworkError,
    StackemicStartupTimeoutError,
    over_http,
)

from tools.optional_test_requirements import built_client_file

pytestmark = pytest.mark.e2e

_WORKSPACE_ROOT = Path(__file__).resolve().parents[4]
_TYPESCRIPT_ROOT = _WORKSPACE_ROOT / "packages" / "clients" / "typescript"
_BROWSER_CLIENT = _TYPESCRIPT_ROOT / "dist" / "browser.js"
_VITE_PLUGIN = _TYPESCRIPT_ROOT / "dist" / "vite.js"
_VITE = _TYPESCRIPT_ROOT / "node_modules" / "vite" / "dist" / "node" / "index.js"
_PROJECT_KEY = "startup-wait-e2e"
_BACKEND_DELAY_SECONDS = 2.0

_MODELS = """
from __future__ import annotations

from stackemic import BaseModel, Session, Stack
from stackemic.schema import Integer, Mapped, String, mapped_column


class StartupTask(Stack(BaseModel)):
    __tablename__ = "startup_wait_tasks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    title: Mapped[str] = mapped_column(String(200), nullable=False)

    def post(self, title: str) -> StartupTask:
        row = StartupTask(title=title)
        Session.add(row)
        Session.commit()
        return row

    def get(self) -> list[StartupTask]:
        return Session.query(StartupTask).order_by(StartupTask.id).all()
"""

# The backend waits before it serves, as a slow `*-serve` process would. With
# lifespan "off" the runtime never becomes ready and every route answers the
# runtime startup contract.
_SERVE = """
from __future__ import annotations

import sys
import time

import uvicorn
from stackemic import Stackemic
from stackemic.adapters.starlette import StarletteAdapter
from stackemic.databases import SQLite

from startup_wait_models import StartupTask

port, delay, lifespan = int(sys.argv[1]), float(sys.argv[2]), sys.argv[3]
api = Stackemic(
    "{project_key}",
    stacks=[StartupTask],
    database=SQLite("tracker.db"),
    prefix="/api",
    mode="dev",
    schema_management={{"mode": "bootstrap"}},
    adapters=[StarletteAdapter()],
    policy_defaults={{"auth": {{"enabled": False, "required": False}}}},
)
time.sleep(delay)
uvicorn.Server(
    uvicorn.Config(api.app, host="127.0.0.1", port=port, log_level="error", lifespan=lifespan)
).run()
"""

_NODE_CLIENT = """
import {{ readFileSync }} from 'node:fs'
import {{ pathToFileURL }} from 'node:url'

const {{ createStackemicClient }} = await import(pathToFileURL({client}).href)
const [origin, timeoutMs] = process.argv.slice(2)
const artifacts = JSON.parse(readFileSync({artifacts}, 'utf8'))
const stackemic = createStackemicClient(artifacts, {{
  baseUrl: origin,
  startup: timeoutMs === 'off' ? false : {{ timeoutMs: Number(timeoutMs) }},
}})
const Tasks = stackemic[Object.keys(artifacts.exports)[0]]
const states = []
stackemic.connection.onStateChange((state) => states.push(state))
console.log('CLIENT_READY')
const started = Date.now()
try {{
  const created = await Tasks.post({{ title: 'Book dentist' }})
  const rows = await Tasks.get()
  console.log(JSON.stringify({{ created, rows, states, elapsedMs: Date.now() - started }}))
}} catch (error) {{
  console.log(JSON.stringify({{
    error: {{ name: error.name, code: error.code, message: error.message }},
    states,
    elapsedMs: Date.now() - started,
  }}))
}}
"""

_VITE_CLIENT = """
import {{ readFileSync }} from 'node:fs'
import {{ pathToFileURL }} from 'node:url'

const {{ createServer }} = await import(pathToFileURL({vite}).href)
const {{ stackemic: stackemicPlugin }} = await import(pathToFileURL({plugin}).href)
const {{ createStackemicClient }} = await import(pathToFileURL({client}).href)

const server = await createServer({{
  root: process.cwd(),
  configFile: false,
  logLevel: 'silent',
  cacheDir: 'vite-cache',
  plugins: [stackemicPlugin({{ projectKey: {project_key}, verbose: false }})],
  server: {{ host: '127.0.0.1', port: 0, hmr: false }},
}})
await server.listen()
try {{
  const {{ port }} = server.httpServer.address()
  const artifacts = JSON.parse(readFileSync({artifacts}, 'utf8'))
  const stackemic = createStackemicClient(artifacts, {{ baseUrl: `http://127.0.0.1:${{port}}` }})
  const Tasks = stackemic[Object.keys(artifacts.exports)[0]]
  const states = []
  stackemic.connection.onStateChange((state) => states.push(state))
  const before = await fetch(`http://127.0.0.1:${{port}}/api/startup_wait_tasks`)
  const beforeBody = await before.json()
  console.log('CLIENT_READY')
  const started = Date.now()
  const created = await Tasks.post({{ title: 'Book dentist' }})
  const rows = await Tasks.get()
  console.log(JSON.stringify({{
    before: {{ status: before.status, retryAfter: before.headers.get('retry-after'), body: beforeBody }},
    created,
    rows,
    states,
    elapsedMs: Date.now() - started,
  }}))
}} finally {{
  await server.close()
}}
"""


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _wait_for_port(port: int, timeout: float = 60.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            if sock.connect_ex(("127.0.0.1", port)) == 0:
                return
        time.sleep(0.05)
    raise AssertionError(f"backend did not listen on port {port}")


class _Project:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.backend = root / "backend"
        self.backend.mkdir()
        (self.backend / "startup_wait_models.py").write_text(_MODELS, encoding="utf-8")
        (self.backend / "serve.py").write_text(
            _SERVE.format(project_key=_PROJECT_KEY), encoding="utf-8"
        )
        self.frontend = root / "frontend"
        self.frontend.mkdir()
        (self.frontend / "index.html").write_text(
            "<!doctype html><title>tracker</title>", encoding="utf-8"
        )
        self.env = {**os.environ, "STACKEMIC_CACHE_DIR": str(root / "cache")}
        self.env.pop("STACKEMIC_DEVTOOLS_ORIGIN", None)
        self.project_cache = root / "cache" / "projects" / _PROJECT_KEY

    @contextmanager
    def backend_process(
        self, port: int, *, delay: float = 0.0, lifespan: str = "on"
    ) -> Iterator[subprocess.Popen[str]]:
        process = subprocess.Popen(
            [sys.executable, "serve.py", str(port), str(delay), lifespan],
            cwd=self.backend,
            env=self.env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        try:
            yield process
        finally:
            process.terminate()
            try:
                process.wait(timeout=15)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
            assert process.stdout is not None
            process.stdout.close()

    def publish_artifacts(self) -> None:
        """Run the backend once so the cache holds its client contract."""
        port = _free_port()
        with self.backend_process(port):
            _wait_for_port(port)
            deadline = time.monotonic() + 60
            while not self.index.is_file() and time.monotonic() < deadline:
                time.sleep(0.1)
        assert self.index.is_file(), f"backend published no client index: {self.index}"
        assert self.artifacts.is_file(), f"backend published no artifacts: {self.artifacts}"

    @property
    def index(self) -> Path:
        return self.project_cache / "clients.json"

    @property
    def artifacts(self) -> Path:
        """The artifact of the default client, as the client index names it."""
        index = json.loads(self.index.read_text(encoding="utf-8"))
        return self.project_cache / index["clients"][index["default"]]

    def node_script(self, name: str, template: str) -> Path:
        script = self.frontend / name
        script.write_text(
            template.format(
                vite=json.dumps(str(_VITE)),
                plugin=json.dumps(str(_VITE_PLUGIN)),
                client=json.dumps(str(_BROWSER_CLIENT)),
                artifacts=json.dumps(str(self.artifacts)),
                project_key=json.dumps(_PROJECT_KEY),
            ),
            encoding="utf-8",
        )
        return script


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Project:
    created = _Project(tmp_path)
    monkeypatch.syspath_prepend(str(created.backend))
    return created


@pytest.fixture
def node() -> str:
    path = shutil.which("node")
    if path is None:
        raise AssertionError("Node.js is required for the client startup E2E tests")
    built_client_file(_BROWSER_CLIENT)
    return path


def _python_client(project: _Project, port: int, *, startup_timeout: float | None) -> Any:
    models = importlib.import_module("startup_wait_models")
    return over_http(
        lambda *_models: models.StartupTask,
        base_url=f"http://127.0.0.1:{port}/api",
        options=StackemicClientOptions(startup_timeout=startup_timeout),
    )


def _run_node_until_ready(
    node: str, project: _Project, script: Path, *args: str
) -> subprocess.Popen[str]:
    process = subprocess.Popen(
        [node, script.name, *args],
        cwd=script.parent,
        env=project.env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    assert process.stdout is not None
    # A bounded wait that works on every platform: a frontend that never starts
    # must fail the test, not hang it.
    lines: queue.Queue[str] = queue.Queue()
    stdout = process.stdout
    threading.Thread(target=lambda: lines.put(stdout.readline()), daemon=True).start()
    try:
        line = lines.get(timeout=60)
    except queue.Empty:
        line = ""
    if line.strip() != "CLIENT_READY":
        process.kill()
        _out, err = process.communicate(timeout=10)
        raise AssertionError(f"node client did not start: {line}{err}")
    return process


def _node_result(process: subprocess.Popen[str]) -> dict[str, Any]:
    out, err = process.communicate(timeout=120)
    assert process.returncode == 0, err or out
    result: dict[str, Any] = json.loads(out.strip().splitlines()[-1])
    return result


def test_python_client_waits_for_a_backend_that_starts_later(project: _Project) -> None:
    port = _free_port()
    client = _python_client(project, port, startup_timeout=60.0)

    with project.backend_process(port, delay=_BACKEND_DELAY_SECONDS):
        started = time.monotonic()
        created = client.post(title="Book dentist")
        rows = client.get()
        elapsed = time.monotonic() - started

    assert created["title"] == "Book dentist"
    assert [row["title"] for row in rows] == ["Book dentist"]
    assert elapsed >= _BACKEND_DELAY_SECONDS


def test_python_client_without_the_startup_wait_fails_on_the_same_backend(
    project: _Project,
) -> None:
    # Control: the scenario above really sends its first request before the
    # backend listens, so the wait, not timing luck, makes it pass.
    port = _free_port()
    client = _python_client(project, port, startup_timeout=None)

    with project.backend_process(port, delay=_BACKEND_DELAY_SECONDS):
        with pytest.raises(StackemicNetworkError):
            client.get()


def test_python_client_reports_a_backend_that_never_becomes_ready(project: _Project) -> None:
    port = _free_port()
    client = _python_client(project, port, startup_timeout=1.5)

    with project.backend_process(port, lifespan="off"):
        _wait_for_port(port)
        started = time.monotonic()
        with pytest.raises(StackemicStartupTimeoutError) as raised:
            client.get()
        elapsed = time.monotonic() - started

    error = raised.value
    assert str(error).startswith(
        f"No ready Stackemic runtime at http://127.0.0.1:{port} after 1.5 s"
    )
    assert isinstance(error.cause, StackemicHttpError)
    assert error.cause.status == 503
    assert error.cause.code == "runtime_not_ready"
    assert {name.lower(): value for name, value in error.cause.headers.items()}[
        "retry-after"
    ] == "1"
    assert 1.5 <= elapsed < 10


def test_typescript_client_waits_for_a_backend_that_starts_later(
    project: _Project, node: str
) -> None:
    project.publish_artifacts()
    port = _free_port()
    script = project.node_script("direct.mjs", _NODE_CLIENT)

    process = _run_node_until_ready(node, project, script, f"http://127.0.0.1:{port}", "60000")
    with project.backend_process(port, delay=_BACKEND_DELAY_SECONDS):
        result = _node_result(process)

    assert "error" not in result, result
    assert result["created"]["title"] == "Book dentist"
    assert [row["title"] for row in result["rows"]] == ["Book dentist"]
    assert result["states"] == ["open"]
    assert result["elapsedMs"] >= _BACKEND_DELAY_SECONDS * 1000


def test_typescript_client_without_the_startup_wait_fails_on_the_same_backend(
    project: _Project, node: str
) -> None:
    project.publish_artifacts()
    port = _free_port()
    script = project.node_script("direct.mjs", _NODE_CLIENT)

    process = _run_node_until_ready(node, project, script, f"http://127.0.0.1:{port}", "off")
    with project.backend_process(port, delay=_BACKEND_DELAY_SECONDS):
        result = _node_result(process)

    assert result["error"]["name"] == "StackemicNetworkError", result
    assert result["states"] == []


def test_typescript_client_reports_a_backend_that_never_becomes_ready(
    project: _Project, node: str
) -> None:
    project.publish_artifacts()
    port = _free_port()
    script = project.node_script("direct.mjs", _NODE_CLIENT)

    with project.backend_process(port, lifespan="off"):
        _wait_for_port(port)
        process = _run_node_until_ready(node, project, script, f"http://127.0.0.1:{port}", "1500")
        result = _node_result(process)

    assert result["error"] == {
        "name": "StackemicStartupTimeoutError",
        "code": "runtime_not_ready",
        "message": (
            f"No ready Stackemic runtime at http://127.0.0.1:{port} after 1500 ms "
            "(runtime_not_ready). Start the backend, or increase startup.timeoutMs."
        ),
    }
    assert result["states"] == ["failed"]
    assert 1500 <= result["elapsedMs"] < 10_000


def test_browser_client_waits_through_the_vite_proxy_for_a_backend_that_starts_later(
    project: _Project, node: str
) -> None:
    built_client_file(_VITE_PLUGIN)
    built_client_file(_VITE)
    project.publish_artifacts()
    port = _free_port()
    script = project.node_script("vite.mjs", _VITE_CLIENT)

    process = _run_node_until_ready(node, project, script)
    with project.backend_process(port, delay=_BACKEND_DELAY_SECONDS):
        result = _node_result(process)

    assert result["before"]["status"] == 503
    assert result["before"]["retryAfter"] == "1"
    assert result["before"]["body"]["detail"]["code"] == "runtime_not_ready"
    assert result["created"]["title"] == "Book dentist"
    assert [row["title"] for row in result["rows"]] == ["Book dentist"]
    assert result["states"] == ["open"]
    assert result["elapsedMs"] >= _BACKEND_DELAY_SECONDS * 1000
