"""The startup report of real processes: servers on a terminal and a pipe, a command, MCP stdio.

A server test gives standard error a real pseudo-terminal, so it sees the bytes that a
person's terminal gets. Standard output is a pipe in every test: it must stay clean.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import sysconfig
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

import httpx
import pytest
from fastmcp import Client
from fastmcp.client.transports import StdioTransport

from ._supervisor import cli, install_application, remove_application

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.skipif(os.name == "nt", reason="needs a POSIX pseudo-terminal"),
]

_WAIT_SECONDS = 60.0
_SGR = re.compile(r"\x1b\[[0-9;]*m")
_TESTS_ENVIRONMENT = ("CI", "NO_COLOR", "STACKEMIC_ENV", "STACKEMIC_DEVTOOLS_ORIGIN")

_APP = """
import os
from pathlib import Path

from stackemic import GET, POST, BaseModel, JobsConfig, Stack, Stackemic
from stackemic.adapters.cli import TyperAdapter
from stackemic.adapters.fastmcp import FastMCPAdapter
from stackemic.adapters.starlette import StarletteAdapter
from stackemic.databases import SQLite

mode = os.environ.get("REPORT_MODE", "dev")


class Note(Stack(BaseModel)):
    __tablename__ = "startup_report_notes"
    id: int | None = None
    title: str

    @GET("/ping", auth=False)
    def ping(self) -> dict[str, bool]:
        return {"ok": True}

    @POST("/add", auth=mode == "prod")
    def add(self, title: str) -> dict[str, bool]:
        return {"ok": True}


api = Stackemic(
    "report-e2e",
    stacks=[Note],
    database=SQLite(":memory:") if mode == "prod" else SQLite("secret-folder.db", journal_mode="wal"),
    jobs=None if mode == "prod" else JobsConfig(),
    adapters=[StarletteAdapter(), FastMCPAdapter(), TyperAdapter()],
    project_root=Path(__file__).resolve().parent,
    prefix="/api",
    mode=mode,
    sync_worker_limit=12,
    startup_report=os.environ.get("REPORT_OPTION", "auto"),
)
server = api.fastmcp.server("default", endpoints="*")
cli = api.typer.application()
app = api.app
"""


@dataclass
class _Process:
    port: int
    stderr: str = ""
    stdout: str = ""

    @property
    def report(self) -> str:
        return _SGR.sub("", self.stderr).replace("\r\n", "\n")


@pytest.fixture
def project(tmp_path: Path) -> Path:
    (tmp_path / "app.py").write_text(_APP, encoding="utf-8")
    return tmp_path


def _environment(**changes: str) -> dict[str, str]:
    environment = {k: v for k, v in os.environ.items() if k not in _TESTS_ENVIRONMENT}
    return {**environment, "TERM": "xterm-256color", **changes}


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


@contextmanager
def _started(
    command: list[str], project: Path, *, terminal: bool, **environment: str
) -> Iterator[tuple[subprocess.Popen[bytes], list[bytes]]]:
    """Run ``command`` and collect its standard error from a terminal or a pipe."""

    reader, writer = os.openpty() if terminal else os.pipe()
    process = subprocess.Popen(
        command,
        cwd=project,
        env=_environment(**environment),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=writer,
    )
    os.close(writer)
    chunks: list[bytes] = []

    def collect() -> None:
        while True:
            try:
                chunk = os.read(reader, 65536)
            except OSError:  # Linux ends a terminal without a writer with EIO
                return
            if not chunk:
                return
            chunks.append(chunk)

    thread = threading.Thread(target=collect)
    thread.start()
    try:
        yield process, chunks
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=10)
        thread.join(timeout=10)
        os.close(reader)


def _serve(
    project: Path,
    *,
    terminal: bool,
    runner: str = "uvicorn",
    options: tuple[str, ...] = (),
    **environment: str,
) -> _Process:
    """Serve one request, stop the server, and return what it wrote."""

    served = _Process(port=_free_port())
    module = (
        ["-m", "uvicorn"]
        if runner == "uvicorn"
        else [
            "-c",
            "import sys; from stackemic.tooling.cli import main; sys.exit(main(sys.argv[1:]))",
            "run",
        ]
    )
    command = [sys.executable, *options, *module, "app:app", "--port", str(served.port)]
    with _started(command, project, terminal=terminal, **environment) as (process, chunks):
        deadline = time.monotonic() + _WAIT_SECONDS
        while True:
            try:
                response = httpx.get(
                    f"http://127.0.0.1:{served.port}/api/startup_report_notes/ping", timeout=5
                )
                break
            except httpx.TransportError:
                assert process.poll() is None, b"".join(chunks).decode()
                assert time.monotonic() < deadline, b"".join(chunks).decode()
                time.sleep(0.1)
        assert response.json() == {"ok": True}, response.text
        process.send_signal(signal.SIGINT)
        stdout, _ = process.communicate(timeout=_WAIT_SECONDS)
    served.stdout = stdout.decode()
    served.stderr = b"".join(chunks).decode()
    return served


def _row(report: str, label: str) -> str:
    (value,) = re.findall(rf"^  {label} +(.+)$", report, flags=re.MULTILINE)
    return str(value)


def test_a_plain_uvicorn_terminal_gets_one_report(project: Path) -> None:
    served = _serve(project, terminal=True)

    assert "\x1b[1mreport-e2e\x1b[0m · dev · ready in " in served.stderr
    assert served.report.count("ready in") == 1
    free_threaded = sysconfig.get_config_var("Py_GIL_DISABLED") == 1
    version = ".".join(map(str, sys.version_info[:3])) + ("t" if free_threaded else "")
    gil = "off" if free_threaded else "on"
    assert _row(served.report, "Python").startswith(f"{version}, GIL {gil}, ")
    assert _row(served.report, "HTTP") == "Starlette, 2 routes, /api"
    assert _row(served.report, "MCP") == "1 server, 2 endpoints, /mcp/default"
    assert _row(served.report, "Database") == "SQLite (WAL), schema up to date"
    assert _row(served.report, "Jobs") == "on"
    assert _row(served.report, "Limits") == "12 sync workers, 30 s request timeout"
    assert _row(served.report, "Auth") == "off, 2 of 2 routes public"
    assert "  ! " not in served.report
    assert served.report.index("ready in") < served.report.index("Application startup complete")
    assert "secret-folder" not in served.report
    assert "ready in" not in served.stdout


def test_stackemic_run_shows_the_address(project: Path) -> None:
    served = _serve(project, terminal=True, runner="stackemic")
    assert _row(served.report, "HTTP").endswith(f", http://127.0.0.1:{served.port}/api")
    assert served.report.count("ready in") == 1
    assert "ready in" not in served.stdout


def test_a_terminal_shows_the_worker_pools(project: Path) -> None:
    (project / "workers.py").write_text(
        "from app import api\n\n"
        'api.workers.pool("notes", endpoints=["Note.*"], processes=2)\n'
        'api.workers.pool("spare", endpoints=["Spare.go"], processes=1)\n',
        encoding="utf-8",
    )
    source = _APP.replace("    stacks=[Note],", "    stacks=[Note, Spare],").replace(
        "\napi = Stackemic(",
        '\nclass Spare(Stack(BaseModel)):\n    @GET("go", auth=False)\n'
        "    def go(self) -> dict[str, bool]:\n        return {}\n\n\napi = Stackemic(",
    )
    (project / "app.py").write_text(source, encoding="utf-8")

    served = _serve(project, terminal=True)

    assert (
        _row(served.report, "Workers")
        == "notes (2 processes, 2 endpoints), spare (1 process, 1 endpoint)"
    )


def test_no_color_gives_a_plain_report(project: Path) -> None:
    served = _serve(project, terminal=True, NO_COLOR="1")
    assert "report-e2e · dev · ready in " in served.stderr
    assert "\x1b[1mreport-e2e" not in served.stderr


@pytest.mark.parametrize(("terminal", "mode"), [(False, "dev"), (False, "prod"), (True, "prod")])
def test_a_pipe_and_production_get_one_json_line(project: Path, terminal: bool, mode: str) -> None:
    served = _serve(project, terminal=terminal, REPORT_MODE=mode)
    (line,) = [line for line in served.stderr.splitlines() if "stackemic.startup_report" in line]
    record = json.loads(line)
    assert record["application"] == "report-e2e"
    assert record["mode"] == mode
    assert record["http"]["routes"] == 2
    codes = [notice["code"] for notice in record["notices"]]
    assert codes == (["closed_routes_without_auth"] if mode == "prod" else [])
    assert record["level"] == ("warning" if mode == "prod" else "info")
    assert "stackemic.startup_report" not in served.stdout


@pytest.mark.parametrize("terminal", [True, False])
def test_off_writes_nothing(project: Path, terminal: bool) -> None:
    served = _serve(project, terminal=terminal, REPORT_OPTION="off")
    assert "Application startup complete" in served.report
    assert "ready in" not in served.report
    assert "stackemic.startup_report" not in served.report


@pytest.mark.skipif(
    sysconfig.get_config_var("Py_GIL_DISABLED") != 1, reason="needs a free-threaded interpreter"
)
def test_a_gil_that_the_operator_enables_is_shown_without_a_notice(project: Path) -> None:
    served = _serve(project, terminal=True, options=("-X", "gil=1"))
    assert "t, GIL on, " in _row(served.report, "Python")
    assert "  ! " not in served.report


@pytest.mark.skipif(
    sysconfig.get_config_var("Py_GIL_DISABLED") != 1 or shutil.which("cc") is None,
    reason="needs a free-threaded interpreter and a C compiler",
)
def test_a_gil_that_an_import_enables_is_a_notice(project: Path) -> None:
    source = project / "old_extension.c"
    source.write_text(
        "#include <Python.h>\n"
        'static struct PyModuleDef module = {PyModuleDef_HEAD_INIT, "old_extension"};\n'
        "PyMODINIT_FUNC PyInit_old_extension(void) { return PyModule_Create(&module); }\n",
        encoding="utf-8",
    )
    include = sysconfig.get_path("include")
    subprocess.run(
        ["cc", "-shared", "-fPIC", f"-I{include}", str(source), "-o", "old_extension.so"],
        cwd=project,
        check=True,
        timeout=_WAIT_SECONDS,
    )
    application = project / "app.py"
    application.write_text("import old_extension\n" + _APP, encoding="utf-8")

    served = _serve(project, terminal=True)

    assert "t, GIL on, " in _row(served.report, "Python")
    assert "  ! The GIL is on: an imported package does not support" in served.report
    assert "has been enabled to load module 'old_extension'" in served.report


def test_a_command_in_a_terminal_writes_no_report(project: Path) -> None:
    (project / "run_cli.py").write_text(
        "from app import cli\n\nif __name__ == '__main__':\n    cli()\n", encoding="utf-8"
    )
    command = [sys.executable, "run_cli.py", "note", "ping"]
    with _started(command, project, terminal=True) as (process, chunks):
        stdout, _ = process.communicate(timeout=_WAIT_SECONDS)
        assert process.returncode == 0, b"".join(chunks).decode()
    assert "ok" in stdout.decode()
    assert "ready in" not in stdout.decode() + b"".join(chunks).decode()


async def test_an_mcp_stdio_server_keeps_its_protocol_clean(project: Path) -> None:
    (project / "run_mcp.py").write_text(
        "from app import api\n\nif __name__ == '__main__':\n"
        "    api.fastmcp.run('default', transport='stdio')\n",
        encoding="utf-8",
    )
    log = project / "stdio.log"
    transport = StdioTransport(
        sys.executable,
        ["run_mcp.py"],
        env=_environment(),
        cwd=str(project),
        keep_alive=False,
        log_file=log,
    )
    async with Client(transport, timeout=_WAIT_SECONDS) as client:
        result = await client.call_tool("note_ping", {})
    assert result.structured_content == {"ok": True}
    assert "startup_report" not in log.read_text(encoding="utf-8")


def test_the_status_of_an_installed_runtime_has_the_report(tmp_path: Path) -> None:
    app = install_application(tmp_path)
    environment = dict(os.environ)
    try:
        cli("runtime", "start", app.name, env=environment)
        status = cli("runtime", "status", app.name, env=environment)
        report = status["startup_report"]
        assert report["application"] == app.name
        assert report["http"]["adapter"] == "starlette"
        assert report["http"]["routes"] == 1
        assert report["python"]["gil_enabled"] is (sysconfig.get_config_var("Py_GIL_DISABLED") != 1)
        cli("runtime", "stop", app.name, env=environment)
        assert cli("runtime", "status", app.name, env=environment).get("startup_report") is None
    finally:
        remove_application(app)
