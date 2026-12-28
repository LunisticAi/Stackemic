from __future__ import annotations

from dataclasses import replace

import anyio
from stackemic import BaseModel, Stack, Stackemic
from stackemic.adapters.starlette import StarletteAdapter
from stackemic.databases import SQLite
from stackemic.tooling.testing.helpers import LifespanTestClient as TestClient
from stackemic.vectors import VectorBackendBuildResult


class Probe(Stack(BaseModel)):
    pass


class _AsyncSessionProbeDatabase(SQLite):
    def __init__(self, session_factory):
        super().__init__()
        self._session_factory = session_factory

    def build(self, ctx=None):
        return replace(
            super().build(ctx),
            session_factory=self._session_factory,
        )


async def _async_session_factory():
    class _Session:
        async def execute(self, *_args, **_kwargs):
            return 1

        async def close(self):
            return None

    yield _Session()


def test_async_session_probe_readiness() -> None:
    app = Stackemic(
        "internal-ready-async",
        stacks=[Probe],
        database=_AsyncSessionProbeDatabase(_async_session_factory),
        mode="dev",
        runtime_tools={"dev": {"health": True, "devtools": False, "loopback": True}},
    )

    with TestClient(app.app) as client:
        response = client.get("/_stackemic/ready")

    assert response.status_code == 200
    body = response.json()
    assert body == {
        "ok": True,
        "code": "ok",
        "checked_at": body["checked_at"],
        "activations": {},
        "sync_workers": {
            "limit": 64,
            "active": 0,
            "detached": 0,
            "oldest_detached_seconds": None,
        },
    }


def test_async_session_probe_failure_returns_503() -> None:
    async def _failing_factory():
        class _Session:
            async def execute(self, *_args, **_kwargs):
                raise RuntimeError("boom")

            async def close(self):
                return None

        yield _Session()

    app = Stackemic(
        "internal-ready-async-failed",
        stacks=[Probe],
        database=_AsyncSessionProbeDatabase(_failing_factory),
        readiness_timeout_seconds=0.25,
        mode="dev",
        runtime_tools={"dev": {"health": True, "devtools": False, "loopback": True}},
    )

    with TestClient(app.app) as client:
        response = client.get("/_stackemic/ready")

    assert response.status_code == 503
    assert response.json()["code"] == "session_probe_failed"


def test_async_session_probe_timeout_uses_redacted_code(tmp_path) -> None:
    async def _timeout_factory():
        class _Session:
            async def execute(self, *_args, **_kwargs):
                await anyio.sleep(0.01)
                return 1

            async def close(self):
                return None

        yield _Session()

    app = Stackemic(
        "internal-ready-async-timeout",
        stacks=[Probe],
        database=_AsyncSessionProbeDatabase(_timeout_factory),
        project_root=tmp_path,
        readiness_timeout_seconds=0.001,
        mode="dev",
        runtime_tools={"dev": {"health": True, "devtools": False, "loopback": True}},
    )

    with TestClient(app.app) as client:
        response = client.get("/_stackemic/ready")

    assert response.status_code == 503
    assert response.json()["code"] == "probe_timeout"


def test_vector_backend_provider_readiness_contributes_to_internal_ready_status() -> None:
    class FailingVectorBackendProvider:
        name = "failing_vectors"
        enabled = True

        def build_vector_backend(self, *, embeddings=None, files):
            return VectorBackendBuildResult(backend=object())

        def vector_backend_config(self):
            return {}

        async def check_vector_readiness(self, app):
            return False, "vector_readiness_failed"

    app = Stackemic(
        "internal-ready-vector-failed",
        stacks=[Probe],
        database=_AsyncSessionProbeDatabase(_async_session_factory),
        adapters=[StarletteAdapter()],
        vectors=FailingVectorBackendProvider(),
        readiness_timeout_seconds=0.25,
        mode="dev",
        runtime_tools={"dev": {"health": True, "devtools": False, "loopback": True}},
    )

    with TestClient(app.app) as client:
        response = client.get("/_stackemic/ready")

    assert response.status_code == 503
    assert response.json()["code"] == "vector_readiness_failed"
