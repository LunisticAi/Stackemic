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
from stackemic import GET, BaseModel, Stack, Stackemic
from stackemic.tooling.testing.helpers import testing_database_for

from ._helpers import runtime_artifacts_path

_SUBPROCESS_TIMEOUT_SECONDS = 180


def _free_port() -> int:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(("127.0.0.1", 0))
            return s.getsockname()[1]
    except OSError as exc:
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


def _pick_endpoint_id(artifacts: dict[str, object]) -> str:
    stacks = artifacts.get("stacks")
    if isinstance(stacks, dict):
        for stack in stacks.values():
            if not isinstance(stack, dict):
                continue
            methods = stack.get("methods")
            if not isinstance(methods, dict):
                continue
            list_method = methods.get("list")
            if isinstance(list_method, dict):
                endpoint_id = list_method.get("endpoint_id")
                if isinstance(endpoint_id, str) and endpoint_id:
                    return endpoint_id
    raise AssertionError("could not resolve list endpoint_id from runtime artifacts")


def test_ts_tarball_consumer_contract(monkeypatch, request) -> None:
    repo_root = Path(__file__).resolve().parents[4]
    typescript_dir = repo_root / "packages" / "clients" / "typescript"
    if not shutil.which("node"):
        raise AssertionError("Node.js is required for tarball consumer contract test")
    if not shutil.which("npm"):
        raise AssertionError("npm is required for tarball consumer contract test")

    with tempfile.TemporaryDirectory() as tmp:
        tmpdir = Path(tmp)
        cache_root = tmpdir / "cache"
        cache_root.mkdir(parents=True, exist_ok=True)
        monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(cache_root))

        npm_build = subprocess.run(
            ["npm", "run", "build", "--silent"],
            cwd=typescript_dir,
            capture_output=True,
            text=True,
            env=os.environ.copy(),
            timeout=_SUBPROCESS_TIMEOUT_SECONDS,
        )
        if npm_build.returncode != 0:
            raise AssertionError(
                f"npm build failed\nstdout: {npm_build.stdout}\nstderr: {npm_build.stderr}"
            )

        npm_pack = subprocess.run(
            ["npm", "pack", "--silent"],
            cwd=typescript_dir,
            capture_output=True,
            text=True,
            env=os.environ.copy(),
            timeout=_SUBPROCESS_TIMEOUT_SECONDS,
        )
        if npm_pack.returncode != 0:
            raise AssertionError(
                f"npm pack failed\nstdout: {npm_pack.stdout}\nstderr: {npm_pack.stderr}"
            )

        tarball_name = npm_pack.stdout.strip().splitlines()[-1].strip()
        tarball_path = typescript_dir / tarball_name
        if not tarball_path.exists():
            raise AssertionError(f"npm pack reported missing tarball: {tarball_path}")
        request.addfinalizer(lambda: tarball_path.unlink(missing_ok=True))

        class Item(BaseModel):
            __tablename__ = "ts_tarball_consumer_items"
            __route__ = "items"
            id: int

            @GET("")
            def list(self) -> list[dict[str, object]]:
                return [{"id": 1, "name": "alpha"}]

        port = _free_port()
        app = Stackemic(
            "ts-tarball-consumer",
            stacks=[Stack(Item)],
            prefix="/api",
            policy_defaults={"auth": {"enabled": False}},
            auth_policy=lambda spec, request, config: None,
            database=testing_database_for([Item]),
            project_root=tmpdir.resolve(),
            runtime_origin=f"http://127.0.0.1:{port}",
            runtime_tools="dev",
        )
        server, thread = _start_server(app.app, port)
        try:
            artifacts_path = runtime_artifacts_path(app)
            artifacts = json.loads(artifacts_path.read_text(encoding="utf-8"))
            endpoint_id = _pick_endpoint_id(artifacts)
            consumer_dir = tmpdir / "ts-consumer"
            consumer_dir.mkdir(parents=True, exist_ok=True)
            npm_init = subprocess.run(
                ["npm", "init", "-y"],
                cwd=consumer_dir,
                capture_output=True,
                text=True,
                env=os.environ.copy(),
                timeout=_SUBPROCESS_TIMEOUT_SECONDS,
            )
            if npm_init.returncode != 0:
                raise AssertionError(
                    f"npm init failed\nstdout: {npm_init.stdout}\nstderr: {npm_init.stderr}"
                )

            npm_install = subprocess.run(
                ["npm", "install", str(tarball_path)],
                cwd=consumer_dir,
                capture_output=True,
                text=True,
                env=os.environ.copy(),
                timeout=_SUBPROCESS_TIMEOUT_SECONDS,
            )
            if npm_install.returncode != 0:
                raise AssertionError(
                    f"npm install tarball failed\nstdout: {npm_install.stdout}\nstderr: {npm_install.stderr}"
                )

            script_path = consumer_dir / "consumer.mjs"
            script_path.write_text(
                (
                    "import fs from 'node:fs';\n"
                    "import { createStackemicClient } from '@lunisticai/stackemic/browser';\n"
                    "const artifacts = JSON.parse(fs.readFileSync(process.env.ARTIFACTS_PATH, 'utf8'));\n"
                    "const endpointId = process.env.ENDPOINT_ID;\n"
                    "const baseUrl = process.env.BASE_URL;\n"
                    "const client = createStackemicClient(artifacts, { baseUrl });\n"
                    "const payload = await client.client.request(endpointId, {});\n"
                    "if (!Array.isArray(payload) || payload[0]?.name !== 'alpha') {\n"
                    "  throw new Error(`unexpected payload: ${JSON.stringify(payload)}`);\n"
                    "}\n"
                ),
                encoding="utf-8",
            )

            env = os.environ.copy()
            env.update(
                {
                    "ARTIFACTS_PATH": str(artifacts_path),
                    "ENDPOINT_ID": endpoint_id,
                    "BASE_URL": f"http://127.0.0.1:{port}/api",
                }
            )
            node_run = subprocess.run(
                ["node", str(script_path)],
                cwd=consumer_dir,
                capture_output=True,
                text=True,
                env=env,
                timeout=_SUBPROCESS_TIMEOUT_SECONDS,
            )
            if node_run.returncode != 0:
                raise AssertionError(
                    f"node consumer failed\nstdout: {node_run.stdout}\nstderr: {node_run.stderr}"
                )
        finally:
            server.should_exit = True
            thread.join(timeout=2)
