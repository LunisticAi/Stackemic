"""Worker pools in every form that an application can have, on real server processes."""

from __future__ import annotations

import os
import signal
import socket
import subprocess
import sys
import textwrap
import time
from collections.abc import Callable, Iterator
from contextlib import suppress
from pathlib import Path
from typing import Any

import httpx
import psutil
import pytest
from stackemic.runtime.application_service.file_exports import (
    APPLICATION_EXPORT_VALUE,
    PAYLOAD_DIRECTORY,
    application_payload_key,
)

pytestmark = pytest.mark.integration

_START_SECONDS = 60.0

_STACK = """
import os

from stackemic import GET, BaseModel, Stack
from stackemic.workers import current_worker


class NAME(Stack(BaseModel)):
    @GET("where", auth=False)
    def where(self) -> dict:
        worker = current_worker()
        return {"pid": os.getpid(), "pool": None if worker is None else worker.pool}
"""

_APPLICATION = """
from pathlib import Path

from stackemic import Stackemic
from stackemic.adapters.starlette import StarletteAdapter
from stackemic.databases import SQLite

IMPORTS

api = Stackemic(
    "NAME",
    stacks=STACKS,
    adapters=[StarletteAdapter()],
    database=SQLite(str(Path(DATA) / "NAME.db")),
    mode="dev",
    prefix="/api",
    schema_management={"mode": "bootstrap"},
    OPTIONS
)
app = api.app
"""

_POOL = """
from MODULE import api

api.workers.pool("POOL", endpoints=["SELECTOR"], processes=1)
"""

_SERVE_MAIN = """

if __name__ == "__main__":
    import os

    import uvicorn

    uvicorn.run(app, port=int(os.environ["PROBE_PORT"]), log_level="warning")
"""

_SERVE_INSTALLED = """
import os
import sys

import uvicorn

from stackemic.runtime.application_service.app_registry import load_installed_application

if __name__ == "__main__":
    api = load_installed_application(sys.argv[1])
    uvicorn.run(api.app, port=int(os.environ["PROBE_PORT"]), log_level="warning")
"""


def _write(path: Path, source: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(source.lstrip("\n"), encoding="utf-8")


def _application(
    path: Path, name: str, data: Path, *, imports: str, stacks: str, options: str = ""
) -> None:
    source = _APPLICATION.replace("IMPORTS", imports).replace("STACKS", stacks)
    source = source.replace("OPTIONS", options).replace("DATA", repr(str(data)))
    _write(path, source.replace("NAME", name))


def _pool(path: Path, module: str, selector: str, pool: str = "heavy") -> None:
    source = _POOL.replace("MODULE", module).replace("SELECTOR", selector)
    _write(path, source.replace("POOL", pool))


def _package(root: Path) -> Path:
    """Write the application as the package ``layout_probe`` in ``root``."""

    package = root / "layout_probe"
    _write(package / "__init__.py", "")
    _write(package / "heavy.py", _STACK.replace("NAME", "Heavy"))
    _application(
        package / "app.py",
        "layout-probe",
        root,
        imports="from layout_probe.heavy import Heavy",
        stacks="[Heavy]",
    )
    _pool(package / "workers.py", "layout_probe.app", "Heavy.*")
    return package


def _flat(root: Path) -> None:
    _write(root / "heavy.py", _STACK.replace("NAME", "Heavy"))
    _application(
        root / "app.py", "layout-probe", root, imports="from heavy import Heavy", stacks="[Heavy]"
    )
    _pool(root / "workers.py", "app", "Heavy.*")


class Server:
    def __init__(self, command: list[str], cwd: Path, port: int, **environment: str) -> None:
        self.port = port
        self.log = cwd / "server.log"
        with self.log.open("w") as log:
            self.process = subprocess.Popen(
                command,
                cwd=cwd,
                env={**os.environ, "PROBE_PORT": str(port), **environment},
                stdout=log,
                stderr=subprocess.STDOUT,
            )

    def get(self, path: str) -> Any:
        """Return the JSON answer, and wait for a server that still starts."""

        deadline = time.monotonic() + _START_SECONDS
        while True:
            try:
                response = httpx.get(f"http://127.0.0.1:{self.port}{path}", timeout=30)
            except httpx.TransportError:
                assert self.process.poll() is None, self.log.read_text()
                assert time.monotonic() < deadline, self.log.read_text()
                time.sleep(0.1)
                continue
            assert response.status_code == 200, response.text + self.log.read_text()
            return response.json()

    def children(self) -> list[psutil.Process]:
        with suppress(psutil.NoSuchProcess):
            return psutil.Process(self.process.pid).children(recursive=True)
        return []

    def stop(self) -> None:
        """Stop the server, and check that none of its processes stays."""

        children = self.children()
        self.process.send_signal(signal.SIGTERM)
        try:
            self.process.wait(30)
            _, alive = psutil.wait_procs(children, timeout=15)
        finally:
            for process in children:
                with suppress(psutil.NoSuchProcess):
                    process.kill()
            if self.process.poll() is None:
                self.process.kill()
                self.process.wait()
        assert not alive, self.log.read_text()


@pytest.fixture
def serve() -> Iterator[Callable[..., Server]]:
    servers: list[Server] = []

    def _serve(command: list[str], cwd: Path, **environment: str) -> Server:
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            port = int(listener.getsockname()[1])
        command = [part.replace("PORT", str(port)) for part in command]
        server = Server([sys.executable, *command], cwd, port, **environment)
        servers.append(server)
        return server

    yield _serve
    errors = []
    for server in servers:
        try:
            server.stop()
        except AssertionError as exc:
            errors.append(exc)
    if errors:
        raise errors[0]


_UVICORN = ["-m", "uvicorn", "--port", "PORT", "--log-level", "warning"]


def _assert_in_pool(server: Server, answer: dict[str, Any], pool: str = "heavy") -> None:
    assert answer["pool"] == pool
    assert answer["pid"] in {child.pid for child in server.children()}


def test_a_flat_local_application(tmp_path: Path, serve: Callable[..., Server]) -> None:
    _flat(tmp_path)
    server = serve([*_UVICORN, "app:app"], tmp_path)

    _assert_in_pool(server, server.get("/api/heavy/where"))


_RELATIVE_DATABASE = """
from stackemic import GET, POST, BaseModel, Session, Stack, Stackemic
from stackemic.adapters.starlette import StarletteAdapter
from stackemic.databases import SQLite
from stackemic.workers import current_worker


class Note(Stack(BaseModel)):
    __tablename__ = "layout_notes"
    text: str

    @POST("write", auth=False)
    def write(self, text: str) -> dict:
        Session.add(Note(text=text))
        return {"pool": current_worker()}

    @GET("texts", auth=False)
    def texts(self) -> dict:
        texts = [text for (text,) in Session.query(Note.text)]
        return {"pool": current_worker().pool, "texts": texts}


api = Stackemic(
    "layout-probe",
    stacks=[Note],
    adapters=[StarletteAdapter()],
    database=SQLite("notes.db"),
    mode="dev",
    schema_management={"mode": "bootstrap"},
)
app = api.app
"""


@pytest.mark.parametrize(
    "command",
    [
        [*_UVICORN, "app:app"],
        ["-m", "stackemic.tooling.cli", "run", "app:app", "--port", "PORT"],
    ],
    ids=["uvicorn", "stackemic-run"],
)
def test_a_relative_database_is_one_file_for_every_process(
    tmp_path: Path, serve: Callable[..., Server], command: list[str]
) -> None:
    _write(tmp_path / "app.py", _RELATIVE_DATABASE)
    _pool(tmp_path / "workers.py", "app", "Note.texts")
    server = serve(command, tmp_path)

    assert server.get("/layout_notes/texts") == {"pool": "heavy", "texts": []}
    url = f"http://127.0.0.1:{server.port}/layout_notes/write"
    written = httpx.post(url, json={"text": "hello"}, timeout=30)
    assert (written.status_code, written.json()) == (201, {"pool": None})
    assert server.get("/layout_notes/texts") == {"pool": "heavy", "texts": ["hello"]}
    assert (tmp_path / "notes.db").is_file()


def test_a_src_local_application(tmp_path: Path, serve: Callable[..., Server]) -> None:
    _package(tmp_path / "src")
    server = serve([*_UVICORN, "--app-dir", "src", "layout_probe.app:app"], tmp_path)

    _assert_in_pool(server, server.get("/api/heavy/where"))


def test_an_application_that_runs_as_a_script(tmp_path: Path, serve: Callable[..., Server]) -> None:
    _flat(tmp_path)
    source = tmp_path / "app.py"
    source.write_text(source.read_text() + _SERVE_MAIN, encoding="utf-8")
    server = serve(["app.py"], tmp_path)

    _assert_in_pool(server, server.get("/api/heavy/where"))


def _wheel_site(project: Path, tmp_path: Path) -> Path:
    """Build the wheel of the project and install it, without its dependencies."""

    site = tmp_path / "site"
    environment = {key: value for key, value in os.environ.items() if key != "PYTHONPATH"}
    wheels = tmp_path / "dist"
    for command in (
        ["uv", "build", "--wheel", "-o", str(wheels), str(project)],
        ["uv", "pip", "install", "--offline", "--no-deps", "--python", sys.executable]
        + ["--target", str(site), "--find-links", str(wheels), "layout-probe"],
    ):
        done = subprocess.run(
            command, capture_output=True, text=True, timeout=300, env=environment, check=False
        )
        assert done.returncode == 0, done.stdout + done.stderr
    return site


def _manifest(project: Path, entry: str, wheel: str) -> None:
    _write(
        project / "pyproject.toml",
        textwrap.dedent(
            """
            [build-system]
            requires = ["hatchling"]
            build-backend = "hatchling.build"

            [project]
            name = "layout-probe"
            version = "0.1.0"
            dependencies = []

            [project.entry-points."stackemic.apps"]
            "layout-probe" = "ENTRY"

            """
        ).replace("ENTRY", entry)
        + wheel,
    )


@pytest.mark.parametrize("layout", ["flat", "src"])
def test_an_installed_wheel(tmp_path: Path, serve: Callable[..., Server], layout: str) -> None:
    project = tmp_path / "project"
    if layout == "flat":
        _flat(project)
        payload = f"{PAYLOAD_DIRECTORY}/{application_payload_key('layout-probe', 'layout-probe')}"
        _manifest(
            project,
            APPLICATION_EXPORT_VALUE,
            '[tool.hatch.build.targets.wheel]\ninclude = ["/*.py"]\n\n'
            f'[tool.hatch.build.targets.wheel.sources]\n"" = "{payload}"\n',
        )
    else:
        _package(project / "src")
        _manifest(
            project,
            "layout_probe.app:api",
            '[tool.hatch.build.targets.wheel]\npackages = ["src/layout_probe"]\n',
        )
    site = _wheel_site(project, tmp_path)
    elsewhere = tmp_path / "elsewhere"
    _write(elsewhere / "serve_installed.py", _SERVE_INSTALLED)
    server = serve(["serve_installed.py", "layout-probe"], elsewhere, PYTHONPATH=str(site))

    _assert_in_pool(server, server.get("/api/heavy/where"))


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX reload")
def test_a_reload_replaces_the_workers(tmp_path: Path, serve: Callable[..., Server]) -> None:
    _flat(tmp_path)
    server = serve([*_UVICORN, "--reload", "app:app"], tmp_path)
    first = server.get("/api/heavy/where")
    _assert_in_pool(server, first)

    _pool(tmp_path / "workers.py", "app", "Heavy.*", "renamed")
    deadline = time.monotonic() + _START_SECONDS
    while (second := server.get("/api/heavy/where"))["pool"] != "renamed":
        assert time.monotonic() < deadline, server.log.read_text()
        time.sleep(0.2)

    _assert_in_pool(server, second, "renamed")
    assert not psutil.pid_exists(first["pid"])


def _with_child(root: Path, *, mode: str, imports: str, stacks: str) -> None:
    """Write a root application that mounts ``child_probe``."""

    _write(root / "child_probe" / "__init__.py", "")
    _write(root / "child_probe" / "inner.py", _STACK.replace("NAME", "Inner"))
    _application(
        root / "child_probe" / "app.py",
        "child-probe",
        root,
        imports="from child_probe.inner import Inner",
        stacks="[Inner]",
    )
    _application(
        root / "app.py",
        "layout-probe",
        root,
        imports=f"from stackemic import App\nfrom child_probe.app import api as child\n{imports}",
        stacks=stacks,
        options=f'apps=[App(child, mode="{mode}")],',
    )


def test_the_root_selects_the_endpoints_of_a_merged_child(
    tmp_path: Path, serve: Callable[..., Server]
) -> None:
    _with_child(tmp_path, mode="merge", imports="", stacks="[]")
    _pool(tmp_path / "workers.py", "app", "Inner.*", "root")
    # The root decides for the whole application, so this file is not loaded.
    _write(tmp_path / "child_probe" / "workers.py", 'raise RuntimeError("loaded")')
    server = serve([*_UVICORN, "app:app"], tmp_path)

    _assert_in_pool(server, server.get("/api/apps/child-probe/inner/where"), "root")


def test_a_merged_child_brings_no_pool(tmp_path: Path, serve: Callable[..., Server]) -> None:
    _with_child(tmp_path, mode="merge", imports="", stacks="[]")
    _pool(tmp_path / "child_probe" / "workers.py", "child_probe.app", "Inner.*", "child")
    server = serve([*_UVICORN, "app:app"], tmp_path)

    assert server.get("/api/apps/child-probe/inner/where")["pool"] is None


def test_a_preserved_child_has_its_own_pool(tmp_path: Path, serve: Callable[..., Server]) -> None:
    _write(tmp_path / "heavy.py", _STACK.replace("NAME", "Heavy"))
    _with_child(tmp_path, mode="preserve", imports="from heavy import Heavy", stacks="[Heavy]")
    _pool(tmp_path / "workers.py", "app", "Heavy.*", "root")
    _pool(tmp_path / "child_probe" / "workers.py", "child_probe.app", "Inner.*", "child")
    server = serve([*_UVICORN, "app:app"], tmp_path)

    _assert_in_pool(server, server.get("/api/heavy/where"), "root")
    _assert_in_pool(server, server.get("/apps/child-probe/api/inner/where"), "child")


def test_a_factory_without_an_exported_application_has_no_pool(
    tmp_path: Path, serve: Callable[..., Server]
) -> None:
    _flat(tmp_path)
    source = (tmp_path / "app.py").read_text()
    _write(
        tmp_path / "app.py",
        "def create_app():\n"
        + textwrap.indent(source.replace("app = api.app", "return api.app"), "    "),
    )
    server = serve([*_UVICORN, "--factory", "app:create_app"], tmp_path)

    assert server.get("/api/heavy/where") == {"pid": server.process.pid, "pool": None}
