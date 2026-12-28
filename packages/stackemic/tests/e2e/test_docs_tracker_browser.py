"""The client code of the frontend guide works in a real browser against its backend."""

from __future__ import annotations

import json
from pathlib import Path

from packages.stackemic.tests.integration.test_docs_learning_path import (
    ROOT,
    _frontend_guide_ts_blocks,
    _run_http_stage,
    tracker_frontend,
)

__all__ = ["tracker_frontend"]


def test_frontend_client_guide_browser_uses_tracker_backend(
    tracker_frontend: tuple[Path, dict[str, object]],
) -> None:
    tmp_path, artifact = tracker_frontend
    _, calls = _frontend_guide_ts_blocks()
    (tmp_path / "consumer.ts").write_text(calls, encoding="utf-8")
    (tmp_path / "client_artifacts.json").write_text(json.dumps(artifact), encoding="utf-8")
    browser_script = ROOT / "packages/stackemic/tests/integration/helpers/docs_tracker_browser.mjs"
    _run_http_stage(
        tmp_path,
        f"""
        import json
        import subprocess

        process = subprocess.Popen(
            ["node", {str(browser_script)!r}, str(Path.cwd()), {str(ROOT)!r}],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            for line in process.stdout:
                request = json.loads(line)
                response = client.request(
                    request["method"], request["path"],
                    content=request["body"],
                    headers={{"Content-Type": "application/json"}},
                )
                process.stdin.write(json.dumps({{
                    "id": request["id"], "status": response.status_code,
                    "body": response.text,
                }}) + "\\n")
                process.stdin.flush()
            stderr = process.stderr.read()
            assert process.wait(timeout=60) == 0, stderr
            rows = client.get("/api/tasks").json()
            assert [row["title"] for row in rows] == ["Buy oat milk", "Book dentist"]
            assert all(row["done"] for row in rows)
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
        """,
    )
