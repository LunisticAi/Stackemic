from __future__ import annotations

import json
import os
import select
import subprocess
import sys
import time
from pathlib import Path


def _send(process: subprocess.Popen[bytes], payload: dict[str, object]) -> None:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    assert process.stdin is not None
    process.stdin.write(f"Content-Length: {len(body)}\r\n\r\n".encode("ascii") + body)
    process.stdin.flush()


def _read(process: subprocess.Popen[bytes], timeout: float = 10.0) -> dict[str, object]:
    assert process.stdout is not None
    if not select.select([process.stdout], [], [], timeout)[0]:
        raise AssertionError("timed out waiting for LSP response")
    headers: dict[str, str] = {}
    while True:
        line = process.stdout.readline()
        if line in {b"\r\n", b"\n"}:
            break
        name, value = line.decode("ascii").split(":", 1)
        headers[name.lower()] = value.strip()
    body = b""
    while missing := int(headers["content-length"]) - len(body):
        chunk = process.stdout.read(missing)
        assert chunk, "the server closed its output inside a message"
        body += chunk
    return json.loads(body)


def _read_until(process: subprocess.Popen[bytes], predicate) -> dict[str, object]:
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        message = _read(process, max(deadline - time.monotonic(), 0.1))
        if predicate(message):
            return message
    raise AssertionError("expected LSP message was not received")


def test_stdio_initialize_open_and_full_change_are_protocol_correct(tmp_path: Path) -> None:
    root = Path(__file__).parents[4]
    environment = os.environ.copy()
    environment["PYTHONPATH"] = os.pathsep.join(
        [str(root / "packages/stackemic/src"), str(root / "packages/tooling/language-server/src")]
    )
    process = subprocess.Popen(
        [sys.executable, "-m", "stackemic_lsp", "--stdio", "--project-root", str(tmp_path)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        # A buffer can hold the next message, and select() then waits for bytes that are already read.
        bufsize=0,
        env=environment,
    )
    uri = (tmp_path / "wire.py").as_uri()
    try:
        _send(
            process,
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "processId": None,
                    "rootUri": tmp_path.as_uri(),
                    "capabilities": {"general": {"positionEncodings": ["utf-16"]}},
                },
            },
        )
        initialized = _read_until(process, lambda message: message.get("id") == 1)
        assert initialized["result"]["capabilities"]["textDocumentSync"]["change"] == 1
        assert (
            "stackemic.refreshMetadata"
            in initialized["result"]["capabilities"]["executeCommandProvider"]["commands"]
        )
        _send(process, {"jsonrpc": "2.0", "method": "initialized", "params": {}})

        opened = (
            "from stackemic import BaseModel, GET\r\n"
            "class User(BaseModel):\r\n"
            " @GET()\r\n"
            " def list(self, café):\r\n"
            "  pass\r\n"
        )
        _send(
            process,
            {
                "jsonrpc": "2.0",
                "method": "textDocument/didOpen",
                "params": {
                    "textDocument": {
                        "uri": uri,
                        "languageId": "python",
                        "version": 1,
                        "text": opened,
                    }
                },
            },
        )
        published = _read_until(
            process,
            lambda message: message.get("method") == "textDocument/publishDiagnostics",
        )
        external = next(
            item
            for item in published["params"]["diagnostics"]
            if item["code"] == "STACKEMIC_EXTERNAL_PARAM_TYPE_REQUIRED"
        )
        assert external["range"] == {
            "start": {"line": 3, "character": 16},
            "end": {"line": 3, "character": 20},
        }

        changed = opened.replace("def list(self, café):", "def list(self) -> None:")
        _send(
            process,
            {
                "jsonrpc": "2.0",
                "method": "textDocument/didChange",
                "params": {
                    "textDocument": {"uri": uri, "version": 2},
                    "contentChanges": [{"text": changed}],
                },
            },
        )
        republished = _read_until(
            process,
            lambda message: message.get("method") == "textDocument/publishDiagnostics",
        )
        assert all(
            item["code"] != "STACKEMIC_EXTERNAL_PARAM_TYPE_REQUIRED"
            for item in republished["params"]["diagnostics"]
        )

        # The command reads the document that the client names, not the server object.
        _send(
            process,
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "workspace/executeCommand",
                "params": {
                    "command": "stackemic.refreshMetadata",
                    "arguments": [{"uri": uri, "text": changed}],
                },
            },
        )
        refreshed = _read_until(process, lambda message: message.get("id") == 3)
        assert refreshed.get("result", refreshed) == {
            "kind": "refresh",
            "message": "Metadata refreshed.",
            "documentCount": 1,
        }
    finally:
        with process:
            if process.poll() is None:
                _send(process, {"jsonrpc": "2.0", "id": 2, "method": "shutdown", "params": None})
                try:
                    _read_until(process, lambda message: message.get("id") == 2)
                except (AssertionError, BrokenPipeError):
                    pass
                try:
                    _send(process, {"jsonrpc": "2.0", "method": "exit", "params": None})
                except BrokenPipeError:
                    pass
                process.wait(timeout=5)
