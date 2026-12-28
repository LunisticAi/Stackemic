"""Shared doubles for the relay tests: a loopback runtime and a black-box relay harness."""

from __future__ import annotations

import json
import os
import queue
import socket
import subprocess
import sys
import sysconfig
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

RUNTIME_A = "00000000-0000-4000-8000-000000000001"
RUNTIME_B = "00000000-0000-4000-8000-000000000002"
PROTOCOL = "2025-06-18"
APP = "users-app"
INITIALIZED = {"jsonrpc": "2.0", "method": "notifications/initialized"}


@dataclass(frozen=True)
class Target:
    url: str
    runtime_id: str
    headers: dict[str, str]
    request_timeout_seconds: float = 5.0
    artifact_identity: str = "artifact-a"


@dataclass
class Recorded:
    method: str
    headers: dict[str, str]
    body: Any
    path: str = ""


Reply = tuple[int, dict[str, str], bytes]


@dataclass
class Runtime:
    """Loopback runtime double that records requests and answers like Streamable HTTP."""

    respond: Callable[[Recorded], Reply]
    requests: list[Recorded] = field(default_factory=list)
    server: ThreadingHTTPServer | None = None

    def target(self, runtime_id: str = RUNTIME_A, token: str = "runtime-token") -> Target:
        assert self.server is not None
        host, port = self.server.server_address[:2]
        return Target(
            url=f"http://{host}:{port}/_stackemic/runtime/mcp/users",
            runtime_id=runtime_id,
            headers={"X-Stackemic-Runtime-Token": token, "Authorization": "Bearer app"},
        )

    def posted(self) -> list[Any]:
        return [request.body for request in self.requests if request.method == "POST"]


@contextmanager
def serve(respond: Callable[[Recorded], Reply]) -> Iterator[Runtime]:
    runtime = Runtime(respond=respond)

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def _handle(self) -> None:
            length = int(self.headers.get("content-length") or 0)
            raw = self.rfile.read(length) if length else b""
            recorded = Recorded(
                method=self.command,
                headers={key.lower(): value for key, value in self.headers.items()},
                body=json.loads(raw) if raw else None,
                path=self.path,
            )
            runtime.requests.append(recorded)
            status, headers, body = runtime.respond(recorded)
            truncate = headers.pop("x-truncate", None) is not None
            self.send_response(status)
            for key, value in headers.items():
                self.send_header(key, value)
            self.send_header("content-length", str(len(body) + (64 if truncate else 0)))
            self.end_headers()
            self.wfile.write(body)
            if truncate:
                self.close_connection = True

        do_GET = do_POST = do_DELETE = _handle

        def log_message(self, *_args: Any) -> None:
            return None

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    runtime.server = server
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield runtime
    finally:
        server.shutdown()
        server.server_close()


def refusing_port() -> int:
    """Return a loopback port with no listener. Call it after runtime doubles bind."""

    with socket.socket() as released:
        released.bind(("127.0.0.1", 0))
        return released.getsockname()[1]


def json_reply(payload: Any, *, session: str | None = "session-1") -> Reply:
    headers = {"content-type": "application/json"}
    if session is not None:
        headers["mcp-session-id"] = session
    return 200, headers, json.dumps(payload).encode()


def sse_reply(*payloads: Any) -> Reply:
    body = "".join(f"event: message\ndata: {json.dumps(item)}\n\n" for item in payloads)
    return 200, {"content-type": "text/event-stream"}, body.encode()


def accepted() -> Reply:
    return 202, {}, b""


def initialize_result(request_id: Any) -> dict[str, Any]:
    return {
        "jsonrpc": "2.0",
        "id": request_id,
        "result": {
            "protocolVersion": PROTOCOL,
            "capabilities": {},
            "serverInfo": {"name": "users", "version": "1"},
        },
    }


def standard(request: Recorded) -> Reply:
    if request.method == "GET":
        return 405, {}, b""
    if request.method == "DELETE":
        return 200, {}, b""
    body = request.body
    if body.get("method") == "initialize":
        return json_reply(initialize_result(body["id"]))
    if "id" not in body or "method" not in body:
        return accepted()
    return json_reply({"jsonrpc": "2.0", "id": body["id"], "result": {"echo": body["method"]}})


def initialize(request_id: Any = 0, client_info: dict[str, Any] | None = None) -> dict[str, Any]:
    params: dict[str, Any] = {"protocolVersion": PROTOCOL, "capabilities": {}}
    if client_info is not None:
        params["clientInfo"] = client_info
    return {"jsonrpc": "2.0", "id": request_id, "method": "initialize", "params": params}


def resolution(
    target: Target,
    *,
    server: str = "users",
    auth: str = "application-context",
    context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """One resolver success object (contract version 1) for a runtime double target."""

    return {
        "version": 1,
        "server": server,
        "auth_contract": auth,
        "target": {
            "url": target.url,
            "runtime_id": target.runtime_id,
            "artifact_identity": target.artifact_identity,
            "request_timeout_seconds": target.request_timeout_seconds,
            "headers": dict(target.headers),
        },
        "context": context if context is not None else {"headers": {"authorization": "Bearer app"}},
    }


def resolver_error(message: str) -> dict[str, Any]:
    return {"version": 1, "error": message}


def relay_executable() -> Path:
    name = "stackemic-fastmcp.exe" if os.name == "nt" else "stackemic-fastmcp"
    path = Path(sysconfig.get_path("scripts")) / name
    assert path.is_file(), f"the relay binary is not installed at {path}"
    return path


_FAKE_RESOLVER = """
import json, os, sys

argv = sys.argv[1:]
stdin = sys.stdin.read() if "--context-stdin" in argv else None
with open(os.environ["FAKE_RESOLVER_LOG"], "a", encoding="utf-8") as log:
    log.write(json.dumps({"argv": argv, "stdin": stdin}) + "\\n")
plan_path = os.environ["FAKE_RESOLVER_PLAN"]
with open(plan_path, encoding="utf-8") as plan_file:
    plan = json.load(plan_file)
entry = plan.pop(0) if plan else {"version": 1, "error": "no resolution planned"}
with open(plan_path, "w", encoding="utf-8") as plan_file:
    json.dump(plan, plan_file)
print("resolver noise", file=sys.stderr)
print(json.dumps(entry), flush=True)
raise SystemExit(1 if "error" in entry else 0)
"""


class RelayHarness:
    """Run the relay binary on real pipes, as an MCP client process would."""

    def __init__(
        self,
        tmp_path: Path,
        resolutions: list[dict[str, Any]],
        *,
        env: dict[str, str] | None = None,
        python: Path | None = None,
        launcher: Path | None = None,
    ) -> None:
        (tmp_path / "fake_resolver.py").write_text(_FAKE_RESOLVER, encoding="utf-8")
        plan = tmp_path / "plan.json"
        plan.write_text(json.dumps(resolutions), encoding="utf-8")
        self._log = tmp_path / "calls.jsonl"
        self._log.write_text("", encoding="utf-8")
        self.process = subprocess.Popen(
            [
                str(relay_executable()),
                "--app",
                APP,
                "--python",
                str(python or sys.executable),
                *(["--launcher", str(launcher)] if launcher is not None else []),
                "--resolver-module",
                "fake_resolver",
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env={
                **os.environ,
                "PYTHONPATH": str(tmp_path),
                "FAKE_RESOLVER_PLAN": str(plan),
                "FAKE_RESOLVER_LOG": str(self._log),
                **(env or {}),
            },
        )
        self.pid = self.process.pid
        self.stderr = b""
        self._lines: queue.Queue[dict[str, Any]] = queue.Queue()
        self._readers = [
            threading.Thread(target=self._read_stdout, daemon=True),
            threading.Thread(target=self._read_stderr, daemon=True),
        ]
        for reader in self._readers:
            reader.start()

    def _read_stdout(self) -> None:
        assert self.process.stdout is not None
        for line in self.process.stdout:
            self._lines.put(json.loads(line))

    def _read_stderr(self) -> None:
        assert self.process.stderr is not None
        self.stderr = self.process.stderr.read()

    def send(self, message: Any) -> None:
        raw = message if isinstance(message, bytes) else json.dumps(message).encode()
        assert self.process.stdin is not None
        self.process.stdin.write(raw + b"\n")
        self.process.stdin.flush()

    def receive(self, timeout: float = 5.0) -> dict[str, Any]:
        return self._lines.get(timeout=timeout)

    def close_stdin(self) -> None:
        assert self.process.stdin is not None
        try:
            self.process.stdin.close()
        except BrokenPipeError:
            pass

    def wait(self, timeout: float = 10.0) -> int:
        code = self.process.wait(timeout)
        for reader in self._readers:
            reader.join(5)
        return code

    def close(self) -> int:
        self.close_stdin()
        return self.wait()

    def resolver_calls(self) -> list[dict[str, Any]]:
        text = self._log.read_text(encoding="utf-8")
        return [json.loads(line) for line in text.splitlines() if line]


def handshake(harness: RelayHarness) -> dict[str, Any]:
    harness.send(initialize(client_info={"name": "claude-code", "version": "2.1"}))
    result = harness.receive()
    harness.send(INITIALIZED)
    return result
