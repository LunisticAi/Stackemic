"""`stackemic run` serves the application forms that the documentation names."""

from __future__ import annotations

import os
import signal
import socket
import subprocess
import sys
import textwrap
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest
from stackemic.tooling.parser import build_parser

APP_SOURCE = textwrap.dedent(
    """
    from stackemic import BaseModel, SchemaManagementConfig, Session, Stack, Stackemic
    from stackemic.databases import SQLite
    from stackemic.schema import Integer, Mapped, mapped_column


    class Task(Stack(BaseModel)):
        __tablename__ = "tasks"

        id: Mapped[int] = mapped_column(Integer, primary_key=True)

        def get(self) -> list["Task"]:
            return Session.query(Task).all()


    def create_app():
        return Stackemic(
            "run-command",
            stacks=[Task],
            database=SQLite("tasks.db"),
            prefix="/api",
            mode="dev",
            policy_defaults={"auth": {"enabled": False, "required": False}},
            schema_management=SchemaManagementConfig(mode="bootstrap"),
        )


    api = create_app()
    app = api.app


    async def bare_asgi(scope, receive, send):
        await app(scope, receive, send)
    """
)


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def _wait_for_ok(url: str, process: subprocess.Popen[str]) -> int:
    deadline = time.monotonic() + 45
    while time.monotonic() < deadline:
        if process.poll() is not None:
            output, _ = process.communicate()
            raise AssertionError(f"server exited {process.returncode}:\n{output}")
        try:
            with urllib.request.urlopen(url, timeout=2) as response:
                return int(response.status)
        except (urllib.error.URLError, ConnectionError, TimeoutError):
            time.sleep(0.2)
    raise AssertionError(f"{url} never answered")


@pytest.mark.integration
@pytest.mark.parametrize(
    "arguments",
    [
        ("app:app",),
        ("app:api",),
        ("app:bare_asgi",),
        ("app:create_app",),
        ("app:app", "--reload"),
        ("app:api", "--reload"),
        ("app:create_app", "--reload"),
        ("app:app", "--processes", "2"),
    ],
    ids=" ".join,
)
def test_console_script_serves_the_application(tmp_path: Path, arguments: tuple[str, ...]) -> None:
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "x"\nversion = "0"\n')
    (tmp_path / "app.py").write_text(APP_SOURCE)
    environment = {key: value for key, value in os.environ.items() if key != "PYTHONPATH"}
    port = _free_port()
    process = subprocess.Popen(
        [
            str(Path(sys.executable).with_name("stackemic")),
            "run",
            *arguments,
            "--port",
            str(port),
        ],
        cwd=tmp_path,
        env=environment,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        start_new_session=True,
    )
    try:
        assert _wait_for_ok(f"http://127.0.0.1:{port}/api/tasks", process) == 200
    finally:
        if process.poll() is None:
            os.killpg(process.pid, signal.SIGTERM)
            try:
                process.communicate(timeout=15)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL)
                process.communicate()


@pytest.mark.integration
def test_run_refuses_the_removed_workers_option() -> None:
    with pytest.raises(SystemExit) as error:
        build_parser().parse_args(["run", "app:app", "--workers", "2"])
    assert error.value.code == 2
