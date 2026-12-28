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
from pydantic import BaseModel as PydanticModel
from pydantic import ConfigDict, Field
from stackemic import GET, POST, BaseModel, Stack

from ._helpers import built_browser_client, make_public_app, runtime_artifacts_path

_SUBPROCESS_TIMEOUT_SECONDS = 30


class StructuredSearchPayload(PydanticModel):
    model_config = ConfigDict(extra="forbid")

    subjects: list[str] = Field(min_length=1)
    limit: int = Field(default=10, ge=1, le=100)


class StructuredSearch(Stack(BaseModel)):
    __tablename__ = "structured_search"
    __route__ = "structured"

    @POST("runs/{run_id}/search")
    def search_run(
        self,
        run_id: str,
        payload: StructuredSearchPayload,
    ) -> dict[str, object]:
        return {
            "run_id": run_id,
            "payload": payload.model_dump(),
            "payload_is_model": isinstance(payload, StructuredSearchPayload),
        }


class ListQuery(Stack(BaseModel)):
    __tablename__ = "list_query"
    __route__ = "list-query"

    @GET("frames")
    def frames(self, ids: list[int] = [], tags: list[str] | None = None) -> dict[str, object]:
        return {"ids": ids, "tags": tags}

    @GET("preset")
    def preset(self, ids: list[int] = [7]) -> dict[str, object]:
        return {"ids": ids}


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

    config = uvicorn.Config(
        app,
        host="127.0.0.1",
        port=port,
        log_level="error",
        lifespan="on",
    )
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


def _pick_endpoint_id(artifacts: dict) -> str:
    stacks = artifacts.get("stacks") if isinstance(artifacts, dict) else None
    if isinstance(stacks, dict):
        for stack in stacks.values():
            methods = stack.get("methods") if isinstance(stack, dict) else None
            if isinstance(methods, dict) and "list" in methods:
                info = methods["list"]
                if isinstance(info, dict):
                    return info.get("endpoint_id") or info.get("id") or "list"

    models = artifacts.get("models") if isinstance(artifacts, dict) else None
    if isinstance(models, dict):
        for model in models.values():
            routes = model.get("routes") if isinstance(model, dict) else None
            if isinstance(routes, dict) and routes:
                return next(iter(routes.keys()))

    routes = artifacts.get("routes") if isinstance(artifacts, dict) else None
    if isinstance(routes, dict) and routes:
        return next(iter(routes.keys()))

    raise AssertionError("Could not locate a client endpoint id in artifacts")


def test_js_client_live_calls(monkeypatch):
    if not shutil.which("node"):
        raise AssertionError("Node.js is required for JS client E2E tests")

    with tempfile.TemporaryDirectory() as tmp:
        tmpdir = Path(tmp)
        cache_root = tmpdir / "cache"
        cache_root.mkdir(parents=True, exist_ok=True)

        monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(cache_root))

        class Item(BaseModel):
            __tablename__ = "js_client_live_items"
            __route__ = "items"
            id: int

            @GET("")
            def list(self) -> list[dict[str, object]]:
                return [{"id": 1, "name": "alpha"}]

        app = make_public_app("e2e", stacks=[Stack(Item)], prefix="/api")

        port = _free_port()
        server, thread = _start_server(app.app, port)

        try:
            artifacts_path = runtime_artifacts_path(app)
            artifacts = json.loads(artifacts_path.read_text())
            endpoint_id = _pick_endpoint_id(artifacts)
            script = tmpdir / "client_test.mjs"
            client_dist = built_browser_client()

            script.write_text(
                """
import fs from 'fs';
import { pathToFileURL } from 'url';

const artifactsPath = process.env.ARTIFACTS_PATH;
const endpointId = process.env.ENDPOINT_ID;
const baseUrl = process.env.BASE_URL;

const artifacts = JSON.parse(fs.readFileSync(artifactsPath, 'utf8'));
const mod = await import(pathToFileURL(process.env.CLIENT_DIST).href);
const stackemic = mod.createStackemicClient(artifacts, { baseUrl });
const result = await stackemic.client.request(endpointId, {});
console.log(JSON.stringify(result));
"""
            )

            env = os.environ.copy()
            env.update(
                {
                    "ARTIFACTS_PATH": str(artifacts_path),
                    "ENDPOINT_ID": endpoint_id,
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
                raise AssertionError(
                    f"node exited {result.returncode}\nstdout: {result.stdout}\nstderr: {result.stderr}"
                )

            payload = json.loads(result.stdout.strip())
            assert payload == [{"id": 1, "name": "alpha"}]
        finally:
            server.should_exit = True
            thread.join(timeout=2)


def test_generated_stack_method_sends_structured_post_body_to_live_runtime(monkeypatch):
    if not shutil.which("node"):
        raise AssertionError("Node.js is required for JS client E2E tests")

    with tempfile.TemporaryDirectory() as tmp:
        tmpdir = Path(tmp)
        cache_root = tmpdir / "cache"
        cache_root.mkdir(parents=True, exist_ok=True)
        monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(cache_root))

        app = make_public_app("structured-post-e2e", stacks=[StructuredSearch], prefix="/api")
        port = _free_port()
        server, thread = _start_server(app.app, port)

        try:
            artifacts_path = runtime_artifacts_path(app)
            artifacts = json.loads(artifacts_path.read_text(encoding="utf-8"))
            stack_entry = next(
                (
                    (stack_id, stack)
                    for stack_id, stack in artifacts["stacks"].items()
                    if "search_run" in stack["methods"]
                ),
                None,
            )
            assert stack_entry is not None
            stack_id, stack = stack_entry
            method = stack["methods"]["search_run"]
            endpoint = artifacts["endpoints"][method["endpoint_id"]]
            assert endpoint["path_params"] == ["run_id"]
            assert endpoint["query_params"] == []
            assert endpoint["request_schema"] is not None
            assert method["path_params"] == endpoint["path_params"]
            assert method["query_params"] == endpoint["query_params"]
            assert method["has_body"] is True
            script = tmpdir / "structured_post_test.mjs"
            client_dist = built_browser_client()
            script.write_text(
                """
import fs from 'fs';
import { pathToFileURL } from 'url';

const artifacts = JSON.parse(fs.readFileSync(process.env.ARTIFACTS_PATH, 'utf8'));
const mod = await import(pathToFileURL(process.env.CLIENT_DIST).href);
const stackemic = mod.createStackemicClient(
  artifacts,
  { baseUrl: process.env.BASE_URL }
);
const result = await stackemic.stacks[process.env.STACK_ID].search_run({
  run_id: 'run-42',
  payload: { subjects: ['Alice'], limit: 7 }
});
console.log(JSON.stringify(result));
""",
                encoding="utf-8",
            )

            env = os.environ.copy()
            env.update(
                {
                    "ARTIFACTS_PATH": str(artifacts_path),
                    "STACK_ID": stack_id,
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
                raise AssertionError(
                    f"node exited {result.returncode}\n"
                    f"stdout: {result.stdout}\n"
                    f"stderr: {result.stderr}"
                )

            assert json.loads(result.stdout.strip()) == {
                "run_id": "run-42",
                "payload": {"subjects": ["Alice"], "limit": 7},
                "payload_is_model": True,
            }
        finally:
            server.should_exit = True
            thread.join(timeout=2)


def test_generated_client_sends_list_query_parameters_to_live_runtime(monkeypatch, tmp_path):
    if not shutil.which("node"):
        raise AssertionError("Node.js is required for JS client E2E tests")

    cache_root = tmp_path / "cache"
    cache_root.mkdir()
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(cache_root))
    app = make_public_app("list-query-e2e", stacks=[ListQuery], prefix="/api")
    port = _free_port()
    server, thread = _start_server(app.app, port)

    try:
        artifacts_path = runtime_artifacts_path(app)
        artifacts = json.loads(artifacts_path.read_text(encoding="utf-8"))
        stack_id, stack = next(
            (stack_id, stack)
            for stack_id, stack in artifacts["stacks"].items()
            if "frames" in stack["methods"]
        )
        endpoint_id = stack["methods"]["frames"]["endpoint_id"]
        ids_schema = artifacts["endpoints"][endpoint_id]["query_param_schemas"]["ids"]
        assert ids_schema == {"type": "array", "items": {"type": "integer"}, "default": []}

        script = tmp_path / "list_query_test.mjs"
        script.write_text(
            """
import fs from 'fs';
import { pathToFileURL } from 'url';

const artifacts = JSON.parse(fs.readFileSync(process.env.ARTIFACTS_PATH, 'utf8'));
const mod = await import(pathToFileURL(process.env.CLIENT_DIST).href);
const stackemic = mod.createStackemicClient(artifacts, { baseUrl: process.env.BASE_URL });
const stack = stackemic.stacks[process.env.STACK_ID];
console.log(JSON.stringify({
  several: await stack.frames({ ids: [1, 2] }),
  one: await stack.frames({ ids: [3] }),
  empty: await stack.frames({ ids: [] }),
  strings: await stack.frames({ tags: ['a&b', 'c,d'] }),
  request: await stackemic.client.request(process.env.ENDPOINT_ID, { query: { ids: [4, 5] } }),
  emptyUsesDefault: await stack.preset({ ids: [] }),
}));
""",
            encoding="utf-8",
        )
        result = subprocess.run(
            ["node", str(script)],
            capture_output=True,
            text=True,
            env={
                **os.environ,
                "ARTIFACTS_PATH": str(artifacts_path),
                "STACK_ID": stack_id,
                "ENDPOINT_ID": endpoint_id,
                "BASE_URL": f"http://127.0.0.1:{port}/api",
                "CLIENT_DIST": str(built_browser_client()),
            },
            timeout=_SUBPROCESS_TIMEOUT_SECONDS,
        )
        assert result.returncode == 0, result.stderr
        assert json.loads(result.stdout) == {
            "several": {"ids": [1, 2], "tags": None},
            "one": {"ids": [3], "tags": None},
            "empty": {"ids": [], "tags": None},
            "strings": {"ids": [], "tags": ["a&b", "c,d"]},
            "request": {"ids": [4, 5], "tags": None},
            "emptyUsesDefault": {"ids": [7]},
        }
    finally:
        server.should_exit = True
        thread.join(timeout=2)
