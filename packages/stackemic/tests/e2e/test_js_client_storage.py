"""E2E tests: JS client performs storage upload → download → delete lifecycle.

Tests verify that the @stackemic/typescript can drive storage operations through
Stackemic HTTP routes backed by MemoryStorage.
"""

from __future__ import annotations

import base64
import io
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
from stackemic import DELETE, GET, POST, BaseModel, Stack

pytest.importorskip("stackemic.adapters.starlette")

from stackemic.runtime.codegen.artifacts import clear_runtime_cache
from stackemic.storage import UploadPolicy
from stackemic.storage.backends.memory import MemoryStorage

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


# Module-level storage referenced by route handlers
_storage = MemoryStorage(base_url="/files", policy=UploadPolicy(max_bytes=1024 * 1024 * 1024))


class StorageE2EItem(Stack(BaseModel)):
    __tablename__ = "storage_e2e_items"

    @POST("")
    async def upload(
        self,
        key: str,
        data_b64: str,
        content_type: str = "application/octet-stream",
    ) -> dict[str, object]:
        raw = base64.b64decode(data_b64)
        stored = await _storage.save(key, io.BytesIO(raw), content_type)
        return {
            "key": stored.key,
            "size": stored.size,
            "url": stored.url,
        }

    @GET("/{key}")
    async def download(self, key: str) -> dict[str, object]:
        content = await _storage.get(key)
        if content is None:
            return {"error": "not_found"}
        return {
            "key": key,
            "data_b64": base64.b64encode(content).decode(),
        }

    @DELETE("/{key}")
    async def remove(self, key: str) -> dict[str, object]:
        deleted = await _storage.delete(key)
        return {"deleted": deleted}


_ENV_KEYS = ("STACKEMIC_CACHE_DIR",)


def _save_env():
    return {k: os.environ.get(k) for k in _ENV_KEYS}


def _restore_env(saved):
    for k, v in saved.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v


def test_js_client_storage_lifecycle():
    """JS client performs upload → download → delete → verify gone."""
    if not shutil.which("node"):
        pytest.skip("Node.js required")

    _storage.clear()
    clear_runtime_cache()
    saved = _save_env()

    try:
        with tempfile.TemporaryDirectory() as tmp:
            tmpdir = Path(tmp)
            cache_root = tmpdir / "cache"
            cache_root.mkdir(parents=True)
            os.environ["STACKEMIC_CACHE_DIR"] = str(cache_root)

            app = make_public_app(
                "storage_e2e",
                stacks=[StorageE2EItem],
                prefix="/api",
            )

            artifacts_path = materialize_runtime_artifacts(app)

            port = _free_port()
            server, thread = _start_server(app.app, port)

            try:
                client_dist = built_browser_client()

                # Read artifacts to find endpoint IDs
                json.loads(artifacts_path.read_text())

                script = tmpdir / "storage_test.mjs"
                script.write_text("""
import fs from 'fs';
import { pathToFileURL } from 'url';

const artifacts = JSON.parse(fs.readFileSync(process.env.ARTIFACTS_PATH, 'utf8'));
const mod = await import(pathToFileURL(process.env.CLIENT_DIST).href);
const stackemic = mod.createStackemicClient(artifacts, { baseUrl: process.env.BASE_URL });

const results = {};

// 1. Upload (POST with body)
const uploadResult = await stackemic.client.request(process.env.UPLOAD_ID, {
    body: {
        key: "e2e-test.txt",
        data_b64: btoa("hello from JS client"),
        content_type: "text/plain",
    },
});
results.upload = uploadResult;

// 2. Download (GET with path param)
const downloadResult = await stackemic.client.request(process.env.DOWNLOAD_ID, {
    pathParams: { key: "e2e-test.txt" },
});
results.download = downloadResult;

// 3. Delete (DELETE with path param)
const deleteResult = await stackemic.client.request(process.env.DELETE_ID, {
    pathParams: { key: "e2e-test.txt" },
});
results.delete = deleteResult;

// 4. Verify gone (GET with path param)
const goneResult = await stackemic.client.request(process.env.DOWNLOAD_ID, {
    pathParams: { key: "e2e-test.txt" },
});
results.gone = goneResult;

console.log(JSON.stringify(results));
""")

                env = os.environ.copy()
                env.update(
                    {
                        "ARTIFACTS_PATH": str(artifacts_path),
                        "UPLOAD_ID": "StorageE2EItem_upload",
                        "DOWNLOAD_ID": "StorageE2EItem_download",
                        "DELETE_ID": "StorageE2EItem_remove",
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

                # Upload succeeded
                assert payload["upload"]["key"] == "e2e-test.txt"
                assert payload["upload"]["size"] == len("hello from JS client")
                assert payload["upload"]["url"] == "/files/e2e-test.txt"

                # Download returns correct content
                downloaded = base64.b64decode(payload["download"]["data_b64"])
                assert downloaded == b"hello from JS client"

                # Delete succeeded
                assert payload["delete"]["deleted"] is True

                # Verify gone
                assert payload["gone"]["error"] == "not_found"
            finally:
                server.should_exit = True
                thread.join(timeout=2)
    finally:
        _restore_env(saved)
