from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from stackemic.adapters.sdk import AdapterContext, RuntimeToolsConfig
from stackemic.adapters.sdk.testing import conformance_internal_surface_service
from stackemic.adapters.swagger.adapter import SwaggerAdapter
from stackemic.tooling.testing.helpers import LifespanTestClient as TestClient


def _context(
    *, runtime_tools: RuntimeToolsConfig, project_key: str = "swagger-guard"
) -> AdapterContext:
    return AdapterContext(
        app_name="demo",
        adapter_name="swagger",
        output_name="swagger",
        is_primary=False,
        config=SimpleNamespace(),
        routes=(),
        bindings=SimpleNamespace(),
        executor=SimpleNamespace(),
        debug_errors=False,
        default_max_body_bytes=1024,
        runtime_tools=runtime_tools,
        runtime_project_ref=SimpleNamespace(key=project_key),
        internal_surfaces=conformance_internal_surface_service(runtime_tools),
    )


def _build_client(runtime_tools: RuntimeToolsConfig, tmp_path, project_key: str) -> TestClient:
    adapter = SwaggerAdapter()
    cache_dir = tmp_path / "projects" / project_key
    cache_dir.mkdir(parents=True, exist_ok=True)
    payload = {"openapi": {"openapi": "3.0.0", "paths": {"/foo": {}}}}
    (Path(cache_dir) / "openapi.json").write_text(json.dumps(payload), encoding="utf-8")
    context = _context(runtime_tools=runtime_tools, project_key=project_key)
    result = adapter.build(context)
    return TestClient(result.mounts[0].app)


def test_swagger_guard_returns_404_when_devtools_disabled(tmp_path, monkeypatch):
    client = _build_client(
        RuntimeToolsConfig(devtools=False, loopback=True), tmp_path, "swagger-devtools-disabled"
    )

    response = client.get("/")

    assert response.status_code == 404
    assert response.json()["detail"]["error"] == "runtime_tools_disabled"


def test_swagger_guard_denies_non_loopback_without_token(tmp_path):
    client = _build_client(
        RuntimeToolsConfig(devtools=True, loopback=False), tmp_path, "swagger-loopback-denied"
    )

    response = client.get("/")

    assert response.status_code == 403
    assert response.json()["detail"]["error"] == "runtime_tools_access_denied"


def test_swagger_guard_allows_valid_bearer_token_when_loopback_disabled(tmp_path):
    client = _build_client(
        RuntimeToolsConfig(devtools=True, loopback=False, tokens=("swagger-token",)),
        tmp_path,
        "swagger-valid-token",
    )

    response = client.get("/", headers={"authorization": "Bearer swagger-token"})

    assert response.status_code == 200
    assert "swagger-ui-bundle.js" in response.text


def test_swagger_guard_denies_missing_token(tmp_path):
    client = _build_client(
        RuntimeToolsConfig(devtools=True, loopback=False, tokens=("swagger-token",)),
        tmp_path,
        "swagger-missing-token",
    )

    response = client.get("/")

    assert response.status_code == 403
    assert response.json()["detail"]["error"] == "runtime_tools_access_denied"


def test_swagger_guard_denies_invalid_token(tmp_path):
    client = _build_client(
        RuntimeToolsConfig(devtools=True, loopback=False, tokens=("swagger-token",)),
        tmp_path,
        "swagger-invalid-token",
    )

    response = client.get("/", headers={"authorization": "Bearer invalid-token"})

    assert response.status_code == 403
    assert response.json()["detail"]["error"] == "runtime_tools_access_denied"
