"""The remote node of the distant end-to-end test, run on a machine on another network.

``python -m packages.adapters.iroh.tests.e2e.remote_node --ticket ... --relays ...`` from the
repository root. It joins the network, serves ``node_app`` with ``uvicorn``, and plays its side
of ``test_network_distant_e2e.py``:

1. write 100 notes and its own profile; call ``whoami`` on the admin and store the answer as the
   note ``remote-whoami``;
2. when the admin notes ``distant-admin-0000`` to ``-0009`` arrive, set their body to
   ``remote-edit`` (the admin sets their title at the same time);
3. when the admin writes the control note ``control-stop`` (its body is the admin's
   ``notes_hash``), check its own view and write the result as the note ``remote-checked``;
4. wait until the admin revokes it, then print one JSON summary line.

It exits 0 only when every check passed, before the deadline.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from .harness import notes_hash

HERE = Path(__file__).resolve().parent
ADMIN_NOTES = [f"distant-admin-{index:04d}" for index in range(100)]
EDITED = ADMIN_NOTES[:10]


class Node:
    def __init__(self, port: int) -> None:
        self.port = port

    def call(self, endpoint: str, body: dict[str, Any] | None = None) -> Any:
        request = urllib.request.Request(
            f"http://127.0.0.1:{self.port}/e2e/{endpoint}",
            data=json.dumps(body or {}).encode(),
            headers={"content-type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=60) as response:
            return json.loads(response.read())

    def ready(self) -> bool:
        try:
            self.call("status")
        except (OSError, urllib.error.URLError):
            return False
        return True


def wait(condition: Any, deadline: float, interval: float = 0.5) -> bool:
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(interval)
    return False


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--ticket", required=True)
    parser.add_argument("--relays", required=True, help="Comma-separated relay URLs")
    parser.add_argument("--deadline-seconds", type=float, default=900.0)
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args(argv)
    deadline = time.monotonic() + args.deadline_seconds
    data = Path(tempfile.mkdtemp(prefix="stackemic-distant-"))
    environment = {
        **os.environ,
        "STACKEMIC_E2E_NAME": "remote",
        "STACKEMIC_E2E_ROLES": "client,runner",
        "STACKEMIC_E2E_QUEUES": "distant",
        "STACKEMIC_E2E_RELAYS": args.relays,
        "STACKEMIC_E2E_DATA": str(data),
        "STACKEMIC_E2E_BIND": "0.0.0.0:0",
        "STACKEMIC_E2E_RETENTION": "60",
        "STACKEMIC_CACHE_DIR": str(data / "cache"),
        "PYTHONPATH": os.pathsep.join(filter(None, [str(HERE), os.environ.get("PYTHONPATH")])),
    }
    checks: dict[str, Any] = {}
    joined = subprocess.run(
        [
            sys.executable,
            "-m",
            "stackemic.tooling.cli",
            "network",
            "join",
            "--app",
            "node_app:api",
            args.ticket,
        ],
        cwd=HERE,
        env=environment,
        capture_output=True,
        text=True,
    )
    checks["joined"] = joined.returncode == 0
    if not checks["joined"]:
        print(json.dumps({"ok": False, "checks": checks, "error": joined.stderr[-2000:]}))
        return 1
    server = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "node_app:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(args.port),
        ],
        cwd=HERE,
        env=environment,
    )
    try:
        node = Node(args.port)
        checks["served"] = wait(node.ready, deadline)
        if not checks["served"]:
            raise RuntimeError("the node did not serve HTTP")
        admin = (data / "keys" / "admin.id").read_text().strip()
        node.call("write_notes", {"prefix": "distant-remote", "count": 100})
        node.call("write_profile", {"name": "remote"})

        def admin_connected() -> bool:
            views = node.call("status")["nodes"]
            return any(view["node_id"] == admin and view["state"] == "connected" for view in views)

        checks["connected"] = wait(admin_connected, deadline)
        answer = node.call("call", {"node": admin, "operation": "Control.whoami"})
        checks["whoami"] = answer.get("data", {}).get("node_id") == admin
        node.call(
            "write_note", {"title": "whoami", "body": json.dumps(answer), "note": "remote-whoami"}
        )

        def ids() -> set[str]:
            return {note["id"] for note in node.call("notes")}

        checks["admin_notes"] = wait(lambda: set(ADMIN_NOTES) <= ids(), deadline)
        checks["edited"] = node.call("edit_notes", {"notes": EDITED, "body": "remote-edit"}) == {
            "edited": len(EDITED)
        }
        checks["stop"] = wait(lambda: "control-stop" in ids(), deadline)
        expected = next(note for note in node.call("notes") if note["id"] == "control-stop")["body"]
        checks["notes_hash"] = wait(
            lambda: notes_hash(node.call("notes"), (None,)) == expected,
            min(deadline, time.monotonic() + 120),
        )
        node.call(
            "write_note",
            {"title": "checked", "body": json.dumps(checks), "note": "remote-checked"},
        )
        checks["revoked"] = wait(lambda: not admin_connected(), deadline)
    except Exception as error:  # report every failure in the summary line
        checks["error"] = repr(error)
    finally:
        server.terminate()
        try:
            server.wait(timeout=30)
        except subprocess.TimeoutExpired:
            server.kill()
    ok = (
        all(value is True for key, value in checks.items() if key != "error")
        and "error" not in checks
    )
    print(json.dumps({"ok": ok, "checks": checks}))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
