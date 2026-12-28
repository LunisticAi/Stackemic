"""E2E tests: JS client receives 429 for rate-limited requests.

Tests verify that the @lunisticai/stackemic correctly handles rate limit errors
from the Starlette adapter when rate limit hooks are configured.
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import tempfile
import threading
import time
import warnings
from pathlib import Path

import pytest
import uvicorn

pytest.importorskip("stackemic.adapters.starlette")

from stackemic import GET, BaseModel, Stack
from stackemic.core.contracts.config import RouteSpec
from stackemic.core.errors import RateLimitError

from ._helpers import built_browser_client, make_public_app, materialize_runtime_artifacts

_SUBPROCESS_TIMEOUT_SECONDS = 30


def _free_port() -> int:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(("127.0.0.1", 0))
            return s.getsockname()[1]
    except OSError as exc:
        # Some sandboxed environments disallow local TCP sockets.
        if getattr(exc, "errno", None) in {1, 13}:
            pytest.skip("Local TCP sockets not permitted in this environment")
        raise


def _start_server(app, port: int):
    def _run_server() -> None:
        with warnings.catch_warnings():
            warnings.filterwarnings(
                "ignore",
                category=DeprecationWarning,
                message=".*websockets\\.legacy is deprecated.*",
            )
            warnings.filterwarnings(
                "ignore",
                category=DeprecationWarning,
                message=".*websockets\\.server\\.WebSocketServerProtocol is deprecated.*",
            )
            server.run()

    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error", lifespan="on")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=_run_server, daemon=True)
    thread.start()
    deadline = time.time() + 5.0
    while not server.started and time.time() < deadline:
        time.sleep(0.05)
    if not server.started:
        server.should_exit = True
        thread.join(timeout=2)
        raise RuntimeError("uvicorn server failed to start")

    return server, thread


class RLItem(Stack(BaseModel)):
    __tablename__ = "rl_e2e_items"

    @GET("", rate_limit="10/minute")
    def list(self) -> list[dict[str, object]]:
        return [{"id": 1, "name": "item"}]


_call_counts: dict[str, int] = {}


def counting_rate_limiter(spec: RouteSpec, request, config) -> dict[str, str]:
    """Rejects after 2 calls."""
    key = f"{spec.owner}_{spec.method_name}"
    _call_counts[key] = _call_counts.get(key, 0) + 1
    count = _call_counts[key]
    limit = 2

    headers = {
        "X-RateLimit-Limit": str(limit),
        "X-RateLimit-Remaining": str(max(0, limit - count)),
    }

    if count > limit:
        raise RateLimitError("Too many requests", retry_after=60)

    return headers


_ENV_KEYS = ("STACKEMIC_CACHE_DIR",)


def _save_env():
    return {k: os.environ.get(k) for k in _ENV_KEYS}


def _restore_env(saved):
    for k, v in saved.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v


def test_js_client_receives_429_on_rate_limit():
    """JS client gets 429 when rate limit hook rejects."""
    if not shutil.which("node"):
        pytest.skip("Node.js required")

    _call_counts.clear()
    saved = _save_env()

    try:
        with tempfile.TemporaryDirectory() as tmp:
            tmpdir = Path(tmp)
            cache_root = tmpdir / "cache"
            cache_root.mkdir(parents=True)
            os.environ["STACKEMIC_CACHE_DIR"] = str(cache_root)

            app = make_public_app(
                "rl_e2e",
                stacks=[RLItem],
                prefix="/api",
                rate_limit_policy=counting_rate_limiter,
            )

            artifacts_path = materialize_runtime_artifacts(app)

            port = _free_port()
            server, thread = _start_server(app.app, port)

            try:
                client_dist = built_browser_client()

                script = tmpdir / "rl_test.mjs"
                script.write_text("""
import fs from 'fs';
import { pathToFileURL } from 'url';

const artifacts = JSON.parse(fs.readFileSync(process.env.ARTIFACTS_PATH, 'utf8'));
const mod = await import(pathToFileURL(process.env.CLIENT_DIST).href);
const stackemic = mod.createStackemicClient(artifacts, { baseUrl: process.env.BASE_URL });

const results = [];

// Make 3 requests: first 2 should succeed, 3rd should be rate limited
for (let i = 0; i < 3; i++) {
    try {
        const data = await stackemic.client.request(process.env.ENDPOINT_ID, {});
        results.push({ status: 200, data });
    } catch (e) {
        results.push({ status: e.status || 0, code: e.code || 'unknown' });
    }
}

console.log(JSON.stringify(results));
""")

                env = os.environ.copy()
                env.update(
                    {
                        "ARTIFACTS_PATH": str(artifacts_path),
                        "ENDPOINT_ID": "RLItem_list",
                        "BASE_URL": f"http://127.0.0.1:{port}/api",
                        "CLIENT_DIST": str(client_dist),
                    }
                )

                result = subprocess.run(
                    ["node", str(script)],
                    capture_output=True,
                    text=True,
                    env=env,
                    timeout=_SUBPROCESS_TIMEOUT_SECONDS,
                )
                if result.returncode != 0:
                    pytest.fail(f"node error: {result.stderr}")

                payload = json.loads(result.stdout.strip())
                assert len(payload) == 3

                # First 2 requests succeed
                assert payload[0]["status"] == 200
                assert payload[1]["status"] == 200

                # 3rd request is rate limited
                assert payload[2]["status"] == 429
            finally:
                server.should_exit = True
                thread.join(timeout=2)
    finally:
        _restore_env(saved)
