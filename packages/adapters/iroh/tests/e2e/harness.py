"""Drive the Docker topology of ``docker/compose.yml`` for the network end-to-end tests.

The driver never reads a node database. It talks to a node only through ``docker compose exec``:
``ctl.py`` for the node's own HTTP endpoints and ``stackemic network`` for the CLI.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Mapping

COMPOSE_FILE = Path(__file__).resolve().parent / "docker" / "compose.yml"
DISTANT_COMPOSE_FILE = Path(__file__).resolve().parent / "docker" / "distant.yml"
INTERNET_COMPOSE_FILE = Path(__file__).resolve().parent / "docker" / "internet.yml"
APP = "node_app:api"


class CommandFailed(AssertionError):
    """A ``docker`` command exited with a status other than zero."""


def docker_available() -> str | None:
    """``None`` when ``docker compose`` works here, else the reason it does not."""

    if shutil.which("docker") is None:
        return "docker is not installed"
    for command in (["docker", "info"], ["docker", "compose", "version"]):
        try:
            result = subprocess.run(command, capture_output=True, text=True, timeout=60)
        except (OSError, subprocess.TimeoutExpired) as error:
            return f"{' '.join(command)} failed: {error}"
        if result.returncode != 0:
            return f"{' '.join(command)} failed: {result.stderr.strip()[:200]}"
    return None


def notes_hash(notes: list[dict[str, Any]], tenants: tuple[str | None, ...]) -> str:
    """Digest of the notes of ``tenants``, control notes (``control-*``) left out.

    The admin and a remote node compare their views with it: neither can read the other's
    database, and a control note changes the table after the digest is taken.
    """

    kept = sorted(
        (
            note
            for note in notes
            if note["tenant_id"] in tenants and not note["id"].startswith("control-")
        ),
        key=lambda note: note["id"],
    )
    return hashlib.sha256(json.dumps(kept, sort_keys=True).encode()).hexdigest()


class Topology:
    """One ``docker compose`` project built from ``compose_files`` (``docker/compose.yml``)."""

    def __init__(
        self,
        project: str | None = None,
        *,
        retention_seconds: float = 2.0,
        compose_files: tuple[Path, ...] = (COMPOSE_FILE,),
    ) -> None:
        self.project = project or f"stackemic-e2e-{uuid.uuid4().hex[:8]}"
        self.compose_files = compose_files
        self.environment = {
            **os.environ,
            "STACKEMIC_E2E_RETENTION": str(retention_seconds),
        }

    # ------------------------------------------------------------------ compose

    def compose(
        self,
        *args: str,
        env: Mapping[str, str] | None = None,
        check: bool = True,
        timeout: float = 600.0,
    ) -> subprocess.CompletedProcess[str]:
        files = [option for path in self.compose_files for option in ("-f", str(path))]
        command = ["docker", "compose", *files, "-p", self.project, *args]
        if env:
            self.environment.update(env)
        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            env=self.environment,
            timeout=timeout,
        )
        if check and result.returncode != 0:
            raise CommandFailed(
                f"{' '.join(args)} exited with {result.returncode}:\n"
                f"{result.stdout[-2000:]}\n{result.stderr[-2000:]}"
            )
        return result

    def build(self) -> None:
        self.compose("build", "admin", timeout=1800.0)

    def up(self, *services: str, env: Mapping[str, str] | None = None) -> None:
        self.compose("up", "-d", "--no-deps", *services, env=env)
        for service in services:
            if service != "relay":
                self.wait_ready(service)

    def wait_ready(self, service: str, timeout: float = 120.0) -> None:
        eventually(
            lambda: self.try_call(service, "status") is not None,
            timeout,
            f"{service} serves HTTP",
            on_timeout=lambda: self.compose("logs", "--tail", "40", service, check=False).stdout,
        )

    def stop(self, *services: str) -> None:
        self.compose("stop", *services)

    def kill(self, *services: str) -> None:
        self.compose("kill", *services)

    def start(self, *services: str) -> None:
        self.compose("start", *services)
        for service in services:
            if service != "relay":
                self.wait_ready(service)

    def container(self, service: str) -> str:
        return self.compose("ps", "-q", "--all", service).stdout.strip()

    def disconnect(self, service: str, network: str) -> None:
        subprocess.run(
            [
                "docker",
                "network",
                "disconnect",
                f"{self.project}_{network}",
                self.container(service),
            ],
            check=True,
            capture_output=True,
        )

    def connect(self, service: str, network: str, *, alias: str | None = None) -> None:
        command = ["docker", "network", "connect"]
        if alias is not None:
            command += ["--alias", alias]
        command += [f"{self.project}_{network}", self.container(service)]
        subprocess.run(command, check=True, capture_output=True)

    def logs(self) -> str:
        return self.compose("logs", "--no-color", "--tail", "200", check=False).stdout

    def down(self) -> None:
        self.compose("--profile", "late", "down", "-v", "--remove-orphans", check=False)

    # ------------------------------------------------------------------ nodes

    def exec(self, service: str, *argv: str, check: bool = True, timeout: float = 120.0) -> str:
        result = self.compose("exec", "-T", service, *argv, check=check, timeout=timeout)
        return result.stdout

    def call(self, service: str, endpoint: str, body: Mapping[str, Any] | None = None) -> Any:
        """Call ``endpoint`` of the node in ``service`` and return its JSON answer."""

        output = self.exec(service, "python", "/e2e/ctl.py", endpoint, json.dumps(body or {}))
        return json.loads(output)

    def try_call(self, service: str, endpoint: str, body: Mapping[str, Any] | None = None) -> Any:
        """Like ``call``, but ``None`` when the node does not answer."""

        result = self.compose(
            "exec",
            "-T",
            service,
            "python",
            "/e2e/ctl.py",
            endpoint,
            json.dumps(body or {}),
            check=False,
            timeout=120.0,
        )
        if result.returncode != 0:
            return None
        return json.loads(result.stdout)

    def cli(self, service: str, *argv: str, check: bool = True) -> str:
        return self.exec(service, "stackemic", "network", *argv, "--app", APP, check=check)

    def invite(self, roles: str, tenant: str | None = None) -> str:
        argv = ["invite", "--roles", roles]
        if tenant is not None:
            argv += ["--tenant", tenant]
        return self.cli("admin", *argv).strip().splitlines()[-1]

    def node_id(self, service: str) -> str:
        return str(self.call(service, "status")["node_id"])

    def views(self, service: str) -> dict[str, dict[str, Any]]:
        """The ``NodeView`` of every other node, by node ID, as ``service`` sees it."""

        return {
            view["node_id"]: view
            for view in self.call(service, "status")["nodes"]
            if view["state"] != "self"
        }


def eventually(
    predicate: Callable[[], Any],
    timeout: float,
    describe: str,
    *,
    observe: Callable[[], Any] | None = None,
    on_timeout: Callable[[], Any] | None = None,
) -> Any:
    """Poll ``predicate`` every 0.25 s until it is true; return its value.

    On timeout the ``AssertionError`` names ``describe`` and the last value of ``observe`` (or of
    the predicate), and ``on_timeout`` output if given.
    """

    deadline = time.monotonic() + timeout
    last: Any = None
    while True:
        try:
            last = predicate()
        except (CommandFailed, ValueError) as error:
            last = error
        if last and not isinstance(last, Exception):
            return last
        if time.monotonic() > deadline:
            seen = observe() if observe is not None else last
            extra = f"\n{on_timeout()}" if on_timeout is not None else ""
            raise AssertionError(
                f"timed out after {timeout:.0f}s: {describe}; last seen: {seen!r}{extra}"
            )
        time.sleep(0.25)


__all__ = ["CommandFailed", "Topology", "docker_available", "eventually", "notes_hash"]
