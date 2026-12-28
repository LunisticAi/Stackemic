"""E2E tests: JS client receives 403 for denied auth and 200 for allowed.

Tests verify that the @lunisticai/stackemic correctly handles permission errors
from the Starlette adapter when permission hooks are configured.
"""

from __future__ import annotations

import pytest

pytest.importorskip("stackemic.adapters.starlette")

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

import uvicorn
from stackemic import GET, BaseModel, Stack, Stackemic
from stackemic.access import Access
from stackemic.core.contracts.config import RouteSpec
from stackemic.core.errors import PermissionDeniedError
from stackemic.runtime.codegen.artifacts import clear_runtime_cache
from stackemic.tooling.testing.helpers import testing_database_for

from ._helpers import built_browser_client, materialize_runtime_artifacts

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


class AuthItem(Stack(BaseModel)):
    __tablename__ = "auth_e2e_items"

    @GET("", permissions=["read"])
    def list(self) -> list[dict[str, object]]:
        return [{"id": 1, "name": "secret"}]


def deny_all(spec: RouteSpec, request, config) -> None:
    raise PermissionDeniedError("Forbidden")


def allow_all(spec: RouteSpec, request, config) -> None:
    pass


_ENV_KEYS = ("STACKEMIC_CACHE_DIR",)


def _save_env():
    return {k: os.environ.get(k) for k in _ENV_KEYS}


def _restore_env(saved):
    for k, v in saved.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v


def test_js_client_receives_403_on_denied():
    """JS client gets 403 when permission hook denies."""
    if not shutil.which("node"):
        pytest.skip("Node.js required")

    saved = _save_env()
    try:
        with tempfile.TemporaryDirectory() as tmp:
            tmpdir = Path(tmp)
            cache_root = tmpdir / "cache"
            cache_root.mkdir(parents=True)
            os.environ["STACKEMIC_CACHE_DIR"] = str(cache_root)

            app = Stackemic(
                "auth_e2e",
                stacks=[AuthItem],
                access=Access(permissions=("read",)),
                prefix="/api",
                auth_policy=deny_all,
                runtime_tools="dev",
                project_root=Path.cwd().resolve(),
                database=testing_database_for([AuthItem]),
            )

            artifacts_path = materialize_runtime_artifacts(app)

            port = _free_port()
            server, thread = _start_server(app.app, port)

            try:
                client_dist = built_browser_client()

                script = tmpdir / "auth_test.mjs"
                script.write_text("""
import fs from 'fs';
import { pathToFileURL } from 'url';

const artifacts = JSON.parse(fs.readFileSync(process.env.ARTIFACTS_PATH, 'utf8'));
const mod = await import(pathToFileURL(process.env.CLIENT_DIST).href);
const stackemic = mod.createStackemicClient(artifacts, { baseUrl: process.env.BASE_URL });

try {
    await stackemic.client.request(process.env.ENDPOINT_ID, {});
    console.log(JSON.stringify({ status: 200 }));
} catch (e) {
    console.log(JSON.stringify({ status: e.status || 0, code: e.code || 'unknown' }));
}
""")

                env = os.environ.copy()
                env.update(
                    {
                        "ARTIFACTS_PATH": str(artifacts_path),
                        "ENDPOINT_ID": "AuthItem_list",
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
                assert payload["status"] == 403
            finally:
                server.should_exit = True
                thread.join(timeout=2)
    finally:
        _restore_env(saved)


def test_js_client_receives_200_when_allowed():
    """JS client gets 200 when permission hook allows."""
    if not shutil.which("node"):
        pytest.skip("Node.js required")

    saved = _save_env()
    try:
        with tempfile.TemporaryDirectory() as tmp:
            tmpdir = Path(tmp)
            cache_root = tmpdir / "cache"
            cache_root.mkdir(parents=True)
            os.environ["STACKEMIC_CACHE_DIR"] = str(cache_root)

            clear_runtime_cache()
            app = Stackemic(
                "auth_e2e",
                stacks=[AuthItem],
                access=Access(permissions=("read",)),
                prefix="/api",
                auth_policy=allow_all,
                runtime_tools="dev",
                project_root=Path.cwd().resolve(),
                database=testing_database_for([AuthItem]),
            )

            artifacts_path = materialize_runtime_artifacts(app)

            port = _free_port()
            server, thread = _start_server(app.app, port)

            try:
                client_dist = built_browser_client()

                script = tmpdir / "auth_ok_test.mjs"
                script.write_text("""
import fs from 'fs';
import { pathToFileURL } from 'url';

const artifacts = JSON.parse(fs.readFileSync(process.env.ARTIFACTS_PATH, 'utf8'));
const mod = await import(pathToFileURL(process.env.CLIENT_DIST).href);
const stackemic = mod.createStackemicClient(artifacts, { baseUrl: process.env.BASE_URL });

const result = await stackemic.client.request(process.env.ENDPOINT_ID, {});
console.log(JSON.stringify(result));
""")

                env = os.environ.copy()
                env.update(
                    {
                        "ARTIFACTS_PATH": str(artifacts_path),
                        "ENDPOINT_ID": "AuthItem_list",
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
                assert payload == [{"id": 1, "name": "secret"}]
            finally:
                server.should_exit = True
                thread.join(timeout=2)
    finally:
        _restore_env(saved)
