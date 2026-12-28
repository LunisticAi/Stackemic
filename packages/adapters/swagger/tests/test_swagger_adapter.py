from __future__ import annotations

import re
from types import SimpleNamespace

import pytest
from stackemic.adapters.sdk import AdapterContext, AdapterMount, RuntimeToolsConfig
from stackemic.adapters.sdk.internal_surface import InternalSurfaceResponse
from stackemic.adapters.sdk.testing import conformance_internal_surface_service
from stackemic.adapters.swagger.adapter import SwaggerAdapter
from stackemic.adapters.swagger.html import content_security_policy, render_swagger_html
from stackemic.tooling.testing.helpers import LifespanTestClient as TestClient


def _context(
    project_key: str = "test-stackemic", runtime_origin: str | None = None
) -> AdapterContext:
    return AdapterContext(
        app_name="demo",
        adapter_name="swagger",
        output_name="swagger",
        is_primary=False,
        config=SimpleNamespace(),
        routes=(),
        bindings=SimpleNamespace(owner_app=None),
        executor=SimpleNamespace(),
        debug_errors=False,
        default_max_body_bytes=1024,
        runtime_tools=RuntimeToolsConfig(devtools=True, loopback=True),
        runtime_project_ref=SimpleNamespace(key=project_key),
        internal_surfaces=conformance_internal_surface_service(
            RuntimeToolsConfig(devtools=True, loopback=True)
        ),
        runtime_origin=runtime_origin,
    )


def test_swagger_adapter_documents_canonical_openapi_route() -> None:
    result = SwaggerAdapter(mount_path="/docs", title="Docs").build(_context())
    from stackemic.adapters.sdk import AdapterDocumentationContext

    context = AdapterDocumentationContext(
        artifacts={}, openapi={}, route_endpoint_ids={}, runtime_origin=None, plugin_applications={}
    )
    document = result.documentation.project(context).document
    assert len(document["entities"]) == 1
    entity = document["entities"][0]
    assert entity["origin"] == "infrastructure" and entity["route_id"] is None
    assert entity["kind"] == "openapi.document"
    assert entity["native_contract"]["dashboard_path"] == "/docs/"
    assert entity["native_contract"]["document_path"] == "/docs/openapi.json"


def test_swagger_adapter_build_mounts_and_routes(monkeypatch):
    context = _context(project_key="swagger-demo")
    adapter = SwaggerAdapter(mount_path="/_stackemic/swagger")
    expected_payload = {"openapi": "3.0.0", "paths": {"/foo": {}}}
    monkeypatch.setattr(
        context.internal_surfaces,
        "openapi",
        lambda _request: InternalSurfaceResponse(expected_payload),
    )
    result = adapter.build(context)

    assert result.target is result.mounts[0].app
    assert isinstance(result.mounts, tuple)
    assert len(result.mounts) == 1
    assert result.mounts[0].path == "/_stackemic/swagger"
    assert isinstance(result.mounts[0], AdapterMount)

    app = result.mounts[0].app
    client = TestClient(app)
    response = client.get("/")
    assert response.status_code == 200
    # The default Content-Security-Policy blocks inline scripts, so the page only names files.
    scripts = re.findall(r"<script([^>]*)>(.*?)</script>", response.text, re.S)
    assert [source for _, source in scripts] == ["", ""]
    for source in re.findall(r'(?:src|href)="\./([^"]+)"', response.text):
        assert client.get(f"/{source}").status_code == 200, source
    assert "img-src 'self' data: blob:" in response.headers["content-security-policy"]
    start = client.get("/assets/start.js").text
    assert "SwaggerUIBundle(" in start and "openapi.json" in start
    assert "http://" not in response.text
    assert "https://" not in response.text
    assert "cdn" not in response.text.lower()
    assert "unpkg" not in response.text.lower()
    assert "jsdelivr" not in response.text.lower()

    response = client.get("/openapi.json")
    assert response.status_code == 200
    assert response.json()["paths"] == {"/foo": {}}

    response = client.get("/assets/swagger-ui.css")
    assert response.status_code == 200


def test_swagger_title_is_text_not_markup() -> None:
    page = render_swagger_html("<script>alert(1)</script> & more")
    assert "<script>alert" not in page
    assert "&lt;script&gt;alert(1)&lt;/script&gt; &amp; more" in page


def test_swagger_adapter_openapi_missing_is_503(monkeypatch):
    context = _context(project_key="swagger-missing")
    adapter = SwaggerAdapter()
    monkeypatch.setattr(
        context.internal_surfaces,
        "openapi",
        lambda _request: InternalSurfaceResponse({}),
    )

    result = adapter.build(context)
    client = TestClient(result.mounts[0].app)

    response = client.get("/openapi.json")
    assert response.status_code == 503
    assert response.json()["code"] == "swagger_openapi_unavailable"


def test_swagger_adapter_openapi_uses_target_base_url_over_runtime_origin(monkeypatch):
    context = _context(
        project_key="swagger-target-base-url", runtime_origin="http://127.0.0.1:7000"
    )
    adapter = SwaggerAdapter(target_base_url="http://127.0.0.1:9000")

    payload = {
        "openapi": "3.0.0",
        "paths": {"/foo": {}},
        "servers": [{"url": "http://cached"}],
    }
    monkeypatch.setattr(
        context.internal_surfaces,
        "openapi",
        lambda _request: InternalSurfaceResponse(payload),
    )
    result = adapter.build(context)
    client = TestClient(result.mounts[0].app)

    response = client.get("/openapi.json")

    assert response.status_code == 200
    assert response.json()["servers"] == [{"url": "http://127.0.0.1:9000"}]


def test_swagger_adapter_openapi_uses_runtime_origin_when_no_target_base_url(monkeypatch):
    context = _context(project_key="swagger-runtime-origin", runtime_origin="http://127.0.0.1:7000")
    adapter = SwaggerAdapter()

    payload = {"openapi": "3.0.0", "paths": {"/foo": {}}}
    monkeypatch.setattr(
        context.internal_surfaces,
        "openapi",
        lambda _request: InternalSurfaceResponse(payload),
    )
    result = adapter.build(context)
    client = TestClient(result.mounts[0].app)

    response = client.get("/openapi.json")

    assert response.status_code == 200
    assert response.json()["servers"] == [{"url": "http://127.0.0.1:7000"}]


def test_swagger_adapter_openapi_defaults_to_root_when_unresolved(monkeypatch):
    context = _context(project_key="swagger-default-root")
    adapter = SwaggerAdapter()

    payload = {"openapi": "3.0.0", "paths": {"/foo": {}}}
    monkeypatch.setattr(
        context.internal_surfaces,
        "openapi",
        lambda _request: InternalSurfaceResponse(payload),
    )
    result = adapter.build(context)
    client = TestClient(result.mounts[0].app)

    response = client.get("/openapi.json")

    assert response.status_code == 200
    assert response.json()["servers"] == [{"url": "/"}]


def test_swagger_supports_factory_refresh() -> None:
    from stackemic.adapters.sdk import NO_ADAPTER_REFRESH

    assert SwaggerAdapter().prepare_refresh(object(), object()) is NO_ADAPTER_REFRESH


@pytest.mark.parametrize(
    ("target", "allowed"),
    [
        (None, "'self'"),
        ("https://api.example/v1?key=1", "'self' https://api.example"),
        ("http://user:secret@127.0.0.1:9000", "'self' http://127.0.0.1:9000"),
        ("/v2", "'self'"),
        ("http://my_host:80", "'self' http://my_host:80"),
        ("https://münchen.example", "'self' https://xn--mnchen-3ya.example"),
        ("http://bücher:8080", "'self' http://xn--bcher-kva:8080"),
    ],
)
def test_the_page_may_call_the_configured_server(target: str | None, allowed: str) -> None:
    policy = content_security_policy(target)

    assert f"connect-src {allowed};" in policy
    assert f"media-src {allowed} blob:;" in policy
    assert "secret" not in policy
    assert "script-src" not in policy


def test_a_target_with_an_invalid_host_is_refused_without_its_password() -> None:
    with pytest.raises(ValueError, match="cannot call the host") as refused:
        content_security_policy("https://user:secret@api.example; script-src *")

    assert "secret" not in str(refused.value)


@pytest.mark.parametrize("target", ["https://{tenant}.api.example/v1", "https://bü..example"])
def test_an_invalid_target_stops_the_build(target: str) -> None:
    with pytest.raises(ValueError, match="cannot call the host"):
        SwaggerAdapter(target_base_url=target).build(_context())
