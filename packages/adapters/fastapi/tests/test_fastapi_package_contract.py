from __future__ import annotations

import json
import subprocess
import sys
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from stackemic import DownloadFile
from stackemic.adapters.fastapi import (
    FastAPIAdapter,
    install_metrics,
)
from stackemic.adapters.fastapi.internal.routes import build_internal_routes
from stackemic.adapters.fastapi.projection import (
    apply_route_openapi_metadata,
    description_for_route,
    operation_id_for_route,
    tags_for_route,
)
from stackemic.adapters.fastapi.request import read_body_capped
from stackemic.adapters.fastapi.runtime.routes import build_routes
from stackemic.adapters.sdk import ExecutionFile, RuntimeToolsConfig
from stackemic.adapters.sdk.testing import (
    AdapterConformanceCase,
    build_conformance_app,
    conformance_context,
    conformance_internal_surface_service,
    conformance_route_spec,
    conformance_route_specs,
)
from stackemic.packaging.distributions import release_line_specifier
from stackemic.runtime.serve.execution.request import TransportInputError
from stackemic.storage import UploadFile

RELEASE_LINE = release_line_specifier()

CONFORMANCE_CASE = AdapterConformanceCase(
    adapter_factory=FastAPIAdapter,
    client_factory=TestClient,
    supports_streaming=True,
    output_kind="asgi",
)


def _app(*, runtime_tools=None):
    app, executor, _routes = build_conformance_app(FastAPIAdapter(), runtime_tools=runtime_tools)
    return app, executor


def test_fastapi_package_exports() -> None:
    import stackemic.adapters.fastapi

    package_root = Path(stackemic.adapters.fastapi.__file__).resolve().parent
    assert (package_root / "py.typed").is_file()
    assert FastAPIAdapter is stackemic.adapters.fastapi.FastAPIAdapter
    assert FastAPIAdapter.output_kind == "asgi"
    assert callable(install_metrics)


@pytest.mark.asyncio
async def test_fastapi_internal_artifact_translation_uses_shared_result() -> None:
    from stackemic.adapters.fastapi.internal.response import to_response
    from stackemic.adapters.sdk.internal_surface import InternalSurfaceResponse

    response = to_response(
        InternalSurfaceResponse(
            {"error": "artifacts_unavailable", "code": "export_contract_failed"},
            status=503,
        ),
        wrap_error=True,
    )

    assert response.status_code == 503
    assert json.loads(response.body) == {
        "detail": {
            "error": "artifacts_unavailable",
            "code": "export_contract_failed",
        }
    }


@pytest.mark.parametrize(
    "import_order",
    (
        ("fastapi.applications", "stackemic.adapters.fastapi"),
        ("stackemic.adapters.fastapi", "fastapi.applications"),
    ),
)
def test_fastapi_import_order_preserves_public_surface(
    import_order: tuple[str, str],
) -> None:
    script = f"""
import importlib
for module_name in {import_order!r}:
    importlib.import_module(module_name)
from fastapi.applications import FastAPI
from stackemic.adapters.fastapi import (
    FastAPIAdapter,
    install_metrics,
)
assert FastAPI.__module__ == "fastapi.applications"
assert FastAPIAdapter.output_kind == "asgi"
assert callable(install_metrics)
"""
    result = subprocess.run(
        [sys.executable, "-c", script],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr


def test_fastapi_adapter_can_be_explicit_primary_output() -> None:
    from stackemic import GET, BaseModel, Stack, Stackemic
    from stackemic.tooling.testing.helpers import testing_database_for

    class User(Stack(BaseModel)):
        __tablename__ = "fastapi_primary_users"

        @GET("")
        def list(self) -> list[dict[str, str]]:
            return [{"name": "Ada"}]

    app = Stackemic(
        "fastapi-primary",
        stacks=[User],
        database=testing_database_for([User]),
        adapters=[FastAPIAdapter()],
        policy_defaults={"auth": {"enabled": False}},
    )

    assert TestClient(app.app).get("/fastapi_primary_users").status_code == 503
    with TestClient(app.app) as client:
        response = client.get("/fastapi_primary_users")

    assert app.outputs["fastapi"].kind == "asgi"
    assert app.app is app.outputs["fastapi"].target
    assert response.status_code == 200
    assert response.json() == [{"name": "Ada"}]


def test_fastapi_adapter_handles_get_routes() -> None:
    app, executor = _app()

    response = CONFORMANCE_CASE.client_factory(app).get("/items/123?filter=active")

    assert response.status_code == 200
    assert response.json() == {"ok": True}
    assert executor.requests[0].path_params == {"item_id": "123"}
    assert executor.requests[0].query_params == {"filter": "active"}
    assert executor.requests[0].payload == {"filter": "active", "item_id": "123"}


def test_fastapi_adapter_handles_post_routes() -> None:
    app, executor = _app()

    response = CONFORMANCE_CASE.client_factory(app).post(
        "/items", json={"name": "widget", "count": 3}
    )

    assert response.status_code == 201
    assert response.json() == {"created": True}
    assert executor.requests[0].payload == {"name": "widget", "count": 3}


def test_fastapi_adapter_applies_sdk_handler_wrappers() -> None:
    route = conformance_route_spec(method="GET", path="/items", method_name="list_items")
    executor = SimpleNamespace(requests=[])

    async def execute(request):
        from stackemic.adapters.sdk import ExecutionResult

        executor.requests.append(request)
        return ExecutionResult(status=200, data={"ok": True})

    executor.execute = execute
    observed = []

    def wrapper(handler, context):
        async def wrapped(request):
            observed.append(context)
            return await handler(request)

        return wrapped

    ctx = conformance_context((route,), executor=executor, adapter_name="fastapi")
    ctx = replace(
        ctx,
        bindings=replace(ctx.bindings, handler_wrappers=(wrapper,)),
    )
    app = FastAPIAdapter().build(ctx).target

    response = TestClient(app).get("/items")

    assert response.status_code == 200
    assert len(observed) == 1
    assert observed[0].route_id == route.id
    assert observed[0].route_path == "/items"


def test_fastapi_adapter_parses_capped_multipart_uploads() -> None:
    route = conformance_route_spec(
        method="POST",
        path="/upload",
        method_name="create_item",
    )
    route.type_info.parameters = {"file": UploadFile}
    app, executor, _routes = build_conformance_app(FastAPIAdapter(), routes=(route,))

    response = TestClient(app).post(
        "/upload",
        files={"file": ("report.pdf", b"%PDF-content", "application/pdf")},
    )

    assert response.status_code == 201
    uploaded = executor.requests[0].payload["file"]
    assert isinstance(uploaded, UploadFile)
    assert uploaded.filename == "report.pdf"
    assert executor.requests[0].transport_request.scope["state"]["route_id"] == route.id


@pytest.mark.parametrize("names", [("only.txt",), ("first.txt", "second.txt")])
def test_fastapi_adapter_binds_list_of_uploads(names: tuple[str, ...]) -> None:
    route = conformance_route_spec(
        method="POST",
        path="/upload",
        method_name="create_item",
    )
    route.type_info.parameters = {"files": list[UploadFile]}
    app, executor, _routes = build_conformance_app(FastAPIAdapter(), routes=(route,))

    response = TestClient(app).post(
        "/upload",
        files=[("files", (name, name.encode(), "text/plain")) for name in names],
    )

    assert response.status_code == 201, response.text
    uploads = executor.requests[0].payload["files"]
    assert isinstance(uploads, list)
    assert [upload.filename for upload in uploads] == list(names)


def test_fastapi_adapter_enforces_multipart_field_limit() -> None:
    route = conformance_route_spec(
        method="POST",
        path="/upload",
        method_name="create_item",
        max_body_bytes=5_000_000,
    )
    app, executor, _routes = build_conformance_app(FastAPIAdapter(), routes=(route,))

    response = TestClient(app).post(
        "/upload",
        files=[(f"field_{index}", (None, "value")) for index in range(1001)],
    )

    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "invalid_form_data"
    assert executor.requests == []


def test_fastapi_adapter_reports_validation_errors() -> None:
    app, executor = _app()

    response = CONFORMANCE_CASE.client_factory(app).post(
        "/items",
        content="{not-json",
        headers={"content-type": "application/json"},
    )

    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "invalid_json"
    assert executor.requests == []


def test_fastapi_adapter_rejects_get_body_payload() -> None:
    app, executor = _app()

    response = CONFORMANCE_CASE.client_factory(app).request(
        "GET",
        "/items/123",
        content='{"name":"widget"}',
        headers={"content-type": "application/json"},
    )

    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "body_not_allowed"
    assert executor.requests == []


def test_fastapi_adapter_preserves_policy_denials() -> None:
    app, _executor = _app()

    response = CONFORMANCE_CASE.client_factory(app).get("/restricted")

    assert response.status_code == 403
    assert response.json()["detail"]["code"] == "permission_denied"


def test_fastapi_adapter_serializes_dataclass_results() -> None:
    app, _executor = _app()

    response = CONFORMANCE_CASE.client_factory(app).get("/payload")

    assert response.status_code == 200
    assert response.json() == {"name": "widget", "count": 2}


def test_fastapi_adapter_streams_chunks() -> None:
    app, _executor = _app()

    response = CONFORMANCE_CASE.client_factory(app).get("/stream")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert response.text == 'data: {"n": 1}\n\ndata: {"n": 2}\n\n'


def test_fastapi_adapter_sends_file_results(tmp_path: Path) -> None:
    clip = tmp_path / "render.bin"
    clip.write_bytes(b"0123456789")
    routes = (
        conformance_route_spec(method="GET", path="/clip", method_name="clip", returns_file=True),
        conformance_route_spec(
            method="GET", path="/report", method_name="report", returns_file=True
        ),
    )
    results = {
        "clip": ExecutionFile(
            status=200,
            file=DownloadFile.from_path(clip, filename="deck.mp4"),
            headers={"x-request-id": "request-1"},
        ),
        "report": ExecutionFile(
            status=200,
            file=DownloadFile.from_bytes(b"a,b\n", filename="résumé.csv", inline=True),
        ),
    }
    app, _executor, _routes = build_conformance_app(
        FastAPIAdapter(), routes=routes, results=results
    )
    client = CONFORMANCE_CASE.client_factory(app)

    clip_response = client.get("/clip", headers={"Range": "bytes=2-5"})
    report_response = client.get("/report")

    assert clip_response.status_code == 206
    assert clip_response.content == b"2345"
    assert clip_response.headers["content-type"] == "video/mp4"
    assert clip_response.headers["content-disposition"] == 'attachment; filename="deck.mp4"'
    assert clip_response.headers["x-request-id"] == "request-1"
    assert report_response.status_code == 200
    assert report_response.content == b"a,b\n"
    assert report_response.headers["content-type"].startswith("text/csv")
    assert report_response.headers["content-disposition"] == (
        "inline; filename*=utf-8''r%C3%A9sum%C3%A9.csv"
    )
    assert report_response.headers["accept-ranges"] == "bytes"

    report_range = client.get("/report", headers={"Range": "bytes=1-2"})
    assert report_range.status_code == 206
    assert report_range.content == b",b"
    assert report_range.headers["content-range"] == "bytes 1-2/4"
    assert report_range.headers["content-disposition"].startswith("inline;")

    past_end = client.get("/report", headers={"Range": "bytes=9-"})
    assert past_end.status_code == 416
    assert past_end.headers["content-range"] == "bytes */4"

    assert set(app.openapi()["paths"]["/clip"]) == {"get"}
    for path, size in (("/clip", clip.stat().st_size), ("/report", 4)):
        head = client.head(path)
        assert head.status_code == 200, path
        assert head.content == b""
        assert head.headers["content-length"] == str(size)
        assert head.headers["accept-ranges"] == "bytes"


def test_fastapi_adapter_provides_documentation_contribution() -> None:
    routes = conformance_route_specs(supports_streaming=False)
    ctx = conformance_context(routes, executor=object(), adapter_name="fastapi")

    from stackemic.adapters.sdk import AdapterDocumentationContribution, adapter_documentation_id

    result = FastAPIAdapter().build(ctx)
    assert isinstance(result.documentation, AdapterDocumentationContribution)
    assert len(result.projection.routes) == len(routes)
    for exposure, route in zip(result.projection.routes, routes):
        assert exposure.surface_name == "default"
        assert exposure.metadata["documentation_entity_id"] == adapter_documentation_id(
            ctx.output_name, "default", "http.operation", f"{route.http_method} {route.path}"
        )


def test_fastapi_adapter_enforces_body_size_limit() -> None:
    route = conformance_route_spec(
        method="POST", path="/items", method_name="create_item", max_body_bytes=8
    )
    app, executor, _routes = build_conformance_app(FastAPIAdapter(), routes=(route,))

    response = CONFORMANCE_CASE.client_factory(app).post("/items", json={"name": "toolong"})

    assert response.status_code == 413
    assert response.json()["detail"]["code"] == "payload_too_large"
    assert executor.requests == []


def test_fastapi_internal_routes_register_with_enabled_runtime_tools() -> None:
    runtime_tools = RuntimeToolsConfig(health=True, devtools=True, loopback=True)
    route = conformance_route_spec(method="GET", path="/items", method_name="list_items")
    app, _executor, _routes = build_conformance_app(
        FastAPIAdapter(), routes=(route,), runtime_tools=runtime_tools
    )
    app.state.stackemic_instance = SimpleNamespace(
        name="demo",
        config=True,
        routes=(route,),
        readiness_timeout_seconds=0.01,
        session_factory=None,
        _plugin_manager=SimpleNamespace(evaluate_readiness=None),
    )

    response = CONFORMANCE_CASE.client_factory(app).get("/_stackemic/health")

    assert response.status_code == 200
    assert response.json()["name"] == "demo"


def test_fastapi_internal_routes_return_404_when_disabled() -> None:
    runtime_tools = RuntimeToolsConfig(health=False, devtools=False, loopback=True)
    route = conformance_route_spec(method="GET", path="/items", method_name="list_items")
    app, _executor, _routes = build_conformance_app(
        FastAPIAdapter(), routes=(route,), runtime_tools=runtime_tools
    )

    response = CONFORMANCE_CASE.client_factory(app).get("/_stackemic/health")

    assert response.status_code == 404


def test_fastapi_internal_routes_access_denied_for_non_loopback() -> None:
    runtime_tools = RuntimeToolsConfig(health=True, devtools=True, loopback=False)
    route = conformance_route_spec(method="GET", path="/items", method_name="list_items")
    app, _executor, _routes = build_conformance_app(
        FastAPIAdapter(), routes=(route,), runtime_tools=runtime_tools
    )

    response = CONFORMANCE_CASE.client_factory(app).get("/_stackemic/health")

    assert response.status_code == 403
    assert response.json()["detail"]["error"] == "runtime_tools_access_denied"


def test_fastapi_internal_router_can_be_built_directly() -> None:
    router = build_internal_routes(
        internal_surfaces=conformance_internal_surface_service(
            RuntimeToolsConfig(health=True, devtools=True, loopback=True)
        ),
        runtime_tools=RuntimeToolsConfig(health=True, devtools=True, loopback=True),
    )

    assert any(route.path == "/_stackemic/health" for route in router.routes)


def test_fastapi_internal_router_mounts_only_requested_runtime_tools() -> None:
    health_router = build_internal_routes(
        internal_surfaces=conformance_internal_surface_service(
            RuntimeToolsConfig(health=True, devtools=False, loopback=True)
        ),
        runtime_tools=RuntimeToolsConfig(health=True, devtools=False, loopback=True),
    )
    devtools_router = build_internal_routes(
        internal_surfaces=conformance_internal_surface_service(
            RuntimeToolsConfig(health=False, devtools=True, loopback=True)
        ),
        runtime_tools=RuntimeToolsConfig(health=False, devtools=True, loopback=True),
    )

    assert {route.path for route in health_router.routes} == {
        "/_stackemic/health",
        "/_stackemic/ready",
    }
    assert {route.path for route in devtools_router.routes} == {
        "/_stackemic/artifacts",
        "/_stackemic/devtools/view",
        "/_stackemic/runtime",
    }


def test_fastapi_openapi_metadata_applies_route_information() -> None:
    route = SimpleNamespace(owner="User", method_name="List.posts")
    ctx = SimpleNamespace()
    route.doc = {"description": "List posts", "tags": ["users", "posts"]}

    metadata = apply_route_openapi_metadata({}, ctx, route)

    assert operation_id_for_route(route) == "User_List_posts"
    assert description_for_route(ctx, route) == "List posts"
    assert tags_for_route(ctx, route) == ["users", "posts"]
    assert metadata["operation_id"] == "User_List_posts"
    assert metadata["description"] == "List posts"
    assert metadata["tags"] == ["users", "posts"]


class _ChunkedRequest:
    def __init__(self, *, headers: dict[str, str], chunks: list[bytes]) -> None:
        self.headers = headers
        self._chunks = chunks

    def stream(self):
        async def _iter():
            for chunk in self._chunks:
                yield chunk
            yield b""

        return _iter()

    async def body(self) -> bytes:
        return b"".join(self._chunks)


@pytest.mark.asyncio
async def test_read_body_capped_fallback_to_body_method() -> None:
    class _BodyOnlyRequest:
        def __init__(self) -> None:
            self.headers = {"content-type": "application/json"}

        async def body(self) -> bytes:
            return b'{"valid": true}'

        def stream(self):
            raise TypeError("no stream")

    result = await read_body_capped(_BodyOnlyRequest(), 10000)
    assert result == b'{"valid": true}'


def test_content_type_requires_application_or_plus_json() -> None:
    from stackemic.adapters.sdk.http import has_json_content_type

    class _Req:
        def __init__(self, ct: str):
            self.headers = {"content-type": ct}

    assert has_json_content_type(_Req("application/json"))
    assert has_json_content_type(_Req("application/vnd.api+json"))
    assert has_json_content_type(_Req("application/json; charset=utf-8"))
    assert not has_json_content_type(_Req("text/json"))
    assert not has_json_content_type(_Req("json"))
    assert not has_json_content_type(_Req(""))


@pytest.mark.parametrize(
    "content_type",
    (
        "application/jsonp",
        "fooapplication/json",
        "application/vnd.api+json-extra",
        "application/json, text/plain",
        "application/*+json",
        "application/foo bar+json",
        "application/(x)+json",
    ),
)
def test_fastapi_adapter_rejects_malformed_json_media_types(content_type: str) -> None:
    app, executor = _app()

    response = TestClient(app).post(
        "/items",
        content='{"name":"widget"}',
        headers={"content-type": content_type},
    )

    assert response.status_code == 415
    assert response.json()["detail"]["code"] == "unsupported_media_type"
    assert executor.requests == []


@pytest.mark.asyncio
async def test_read_body_capped_rejects_oversized_stream() -> None:
    request = _ChunkedRequest(
        headers={"content-type": "application/json"},
        chunks=[b"x" * 600, b"y" * 600],
    )

    with pytest.raises(TransportInputError) as exc:
        await read_body_capped(request, 1000)

    assert exc.value.status == 413


@pytest.mark.asyncio
async def test_read_body_rejects_oversized_content_length_before_stream() -> None:
    request = _ChunkedRequest(
        headers={"content-type": "application/json", "content-length": "5000"},
        chunks=[b"x" * 100],
    )

    with pytest.raises(TransportInputError) as exc:
        await read_body_capped(request, 1000)

    assert exc.value.status == 413


def test_fastapi_adapter_websocket_routes_raise_not_implemented() -> None:
    ws_route = conformance_route_spec(method="WEBSOCKET", path="/ws", method_name="connect")
    ctx = conformance_context(
        routes=[ws_route],
        executor=object(),
        adapter_name="fastapi",
    )

    with pytest.raises(
        NotImplementedError, match="FastAPIAdapter does not support WebSocket routes"
    ):
        build_routes(ctx, app=FastAPI())


def test_fastapi_metrics_middleware_records_requests() -> None:
    from fastapi import FastAPI

    app = FastAPI()
    recorded: list[dict[str, object]] = []
    install_metrics(app, recorded.append)

    @app.get("/metrics")
    def _metrics() -> dict[str, bool]:
        return {"ok": True}

    response = CONFORMANCE_CASE.client_factory(app).get("/metrics")

    assert response.status_code == 200
    assert recorded == [{"method": "GET", "path": "/metrics", "status": 200}]


def test_http_documentation_matches_registered_routes() -> None:
    import tomllib

    from fastapi import Cookie, FastAPI, Header, Query
    from pydantic import BaseModel
    from stackemic.adapters.fastapi.documentation import PACKAGE_REQUIREMENTS, create_documentation
    from stackemic.adapters.sdk import AdapterDocumentationContext
    from stackemic.adapters.sdk.documentation import validate_adapter_documentation

    route = conformance_route_spec(method="POST", path="/items/{item_id}", method_name="read_item")
    ctx = conformance_context(
        (route,), executor=object(), adapter_name="fastapi", output_name="http"
    )

    class Related(BaseModel):
        name: str

    class Item(BaseModel):
        related: Related

    class Body(BaseModel):
        value: str

    native_app = FastAPI()

    def read_item(
        item_id: str,
        filter: str = Query(""),
        header_filter: str = Header("", alias="filter"),
        cookie_filter: str = Cookie("", alias="filter"),
        body: Body = ...,
    ) -> Item:
        return Item(
            related=Related(name=item_id + filter + header_filter + cookie_filter + body.value)
        )

    read_item.__annotations__ = {
        "item_id": str,
        "filter": str,
        "header_filter": str,
        "cookie_filter": str,
        "body": Body,
        "return": Item,
    }

    class Unrelated(BaseModel):
        value: int

    def read_unrelated() -> Unrelated:
        return Unrelated(value=1)

    Item.model_rebuild(_types_namespace={"Related": Related})
    native_app.get("/unrelated", response_model=Unrelated)(read_unrelated)
    native_app.post(
        "/items/{item_id}",
        name="items:read_item",
        operation_id="items_read_item",
        response_model=Item,
    )(read_item)
    context = AdapterDocumentationContext(
        artifacts={},
        openapi={},
        route_endpoint_ids={route.id: "endpoint-read"},
        runtime_origin="https://api.example.test",
        plugin_applications={},
    )
    result = create_documentation(ctx, native_app).project(context)
    document = validate_adapter_documentation(
        result.document,
        output_name="http",
        adapter_name="fastapi",
        route_endpoint_ids=context.route_endpoint_ids,
        plugin_ids=(),
    )

    assert PACKAGE_REQUIREMENTS == [
        {"distribution": "stackemic-core", "version_specifier": RELEASE_LINE},
        {"distribution": "fastapi", "version_specifier": ">=0.162.5,<1"},
        {"distribution": "python-multipart", "version_specifier": ">=0.0.33,<1"},
    ]
    with open(Path(__file__).parents[1] / "pyproject.toml", "rb") as package_file:
        dependencies = tomllib.load(package_file)["project"]["dependencies"]
    assert {p["distribution"] + p["version_specifier"] for p in PACKAGE_REQUIREMENTS} == set(
        dependencies
    )
    assert [entity["route_id"] for entity in document["entities"]] == [route.id]
    entity = document["entities"][0]
    native_schema = native_app.openapi()
    assert (
        entity["native_contract"]["operation"] == native_schema["paths"]["/items/{item_id}"]["post"]
    )
    assert (
        entity["native_contract"]["components"]["schemas"]["Item"]
        == native_schema["components"]["schemas"]["Item"]
    )
    native_schemas = entity["native_contract"]["components"]["schemas"]
    assert {"Body", "Item", "Related"} <= set(native_schemas)
    assert "Unrelated" in native_schema["components"]["schemas"]
    assert "Unrelated" not in native_schemas
    input_parameters = entity["input_schema"]["properties"]["parameters"]["properties"]
    assert input_parameters["path"]["properties"]["item_id"]["type"] == "string"
    assert input_parameters["query"]["properties"]["filter"]["type"] == "string"
    assert input_parameters["header"]["properties"]["filter"]["type"] == "string"
    assert input_parameters["cookie"]["properties"]["filter"]["type"] == "string"
    assert entity["input_schema"]["properties"]["body"]["$ref"]
    component_schemas = native_schema["components"]["schemas"]
    assert entity["input_schema"]["components"] == {"schemas": {"Body": component_schemas["Body"]}}
    assert entity["output_schema"]["components"] == {
        "schemas": {name: component_schemas[name] for name in ("Item", "Related")}
    }
    assert entity["output_schema"]["$ref"]


def test_http_documentation_preserves_required_parameter_groups() -> None:
    from jsonschema import Draft202012Validator
    from stackemic.adapters.fastapi.documentation import _input_schema

    schema = _input_schema(
        {
            "parameters": [
                {"name": "item_id", "in": "path", "required": True, "schema": {"type": "string"}},
                {"name": "page", "in": "query", "required": True, "schema": {"type": "integer"}},
                {"name": "trace", "in": "header", "schema": {"type": "string"}},
            ],
            "requestBody": {
                "required": True,
                "content": {"application/json": {"schema": {"type": "object"}}},
            },
        }
    )
    assert schema is not None
    validator = Draft202012Validator(schema)

    assert not validator.is_valid({})
    assert not validator.is_valid({"body": {}})
    assert not validator.is_valid({"parameters": {}, "body": {}})
    assert not validator.is_valid({"parameters": {"path": {"item_id": "x"}}, "body": {}})
    assert not validator.is_valid({"parameters": {"query": {"page": 1}}, "body": {}})
    assert validator.is_valid(
        {"parameters": {"path": {"item_id": "x"}, "query": {"page": 1}}, "body": {}}
    )
    assert set(schema["required"]) == {"parameters", "body"}

    optional_schema = _input_schema(
        {"parameters": [{"name": "q", "in": "query", "schema": {"type": "string"}}]}
    )
    assert optional_schema is not None
    assert Draft202012Validator(optional_schema).is_valid({})


def test_http_documentation_matches_openapi_path_converter() -> None:
    from stackemic.adapters.fastapi.documentation import _operation

    operation = {"operationId": "read_path"}
    openapi = {"paths": {"/items/{item_id}": {"get": operation}}}

    assert _operation(openapi, "GET", "/items/{item_id:path}") is operation

    websocket = conformance_route_spec(method="WEBSOCKET", path="/ws", method_name="connect")
    unsupported_ctx = conformance_context((websocket,), executor=object(), adapter_name="fastapi")
    with pytest.raises(
        NotImplementedError, match="FastAPIAdapter does not support WebSocket routes"
    ):
        build_routes(unsupported_ctx, app=FastAPI())


class _RouteHeaderMiddleware:
    def __init__(self, app, value: str) -> None:
        self.app = app
        self.value = value

    async def __call__(self, scope, receive, send) -> None:
        async def send_with_header(message) -> None:
            if message["type"] == "http.response.start":
                headers = [
                    *message.get("headers", []),
                    (b"x-route-middleware", self.value.encode()),
                ]
                message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, send_with_header)


class _RouteBoom(Exception):
    pass


def _route_binding_app(*, execute, **binding_overrides):
    route = conformance_route_spec(method="GET", path="/items", method_name="list_items")
    executor = SimpleNamespace(execute=execute)
    ctx = conformance_context((route,), executor=executor, adapter_name="fastapi")
    ctx = replace(ctx, bindings=replace(ctx.bindings, **binding_overrides))
    return FastAPIAdapter().build(ctx).target


def test_route_middlewares_reach_the_served_route() -> None:
    async def execute(request):
        from stackemic.adapters.sdk import ExecutionResult

        return ExecutionResult(status=200, data={"ok": True})

    app = _route_binding_app(
        execute=execute,
        route_middlewares=((_RouteHeaderMiddleware, {"value": "applied"}),),
    )

    response = TestClient(app).get("/items")

    assert response.status_code == 200
    assert response.headers["x-route-middleware"] == "applied"


def test_route_exception_handlers_reach_the_served_route() -> None:
    from fastapi.responses import JSONResponse

    async def execute(request):
        raise _RouteBoom("boom")

    async def handle_boom(request, exc):
        return JSONResponse({"handled": str(exc)}, status_code=418)

    app = _route_binding_app(execute=execute, route_exception_handlers={_RouteBoom: handle_boom})

    response = TestClient(app).get("/items")

    assert response.status_code == 418
    assert response.json() == {"handled": "boom"}
