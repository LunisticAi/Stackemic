import pytest
from stackemic import GET, POST, BaseModel, DownloadFile, SecureHeaders, Stack, Stackemic
from stackemic.core.errors import PermissionDeniedError
from stackemic.tooling.testing.helpers import LifespanTestClient as TestClient
from stackemic.tooling.testing.helpers import testing_database_for
from stackemic.websocket import WEBSOCKET


@pytest.mark.integration
def test_http_requires_auth_by_default():
    class Ping(BaseModel):
        __tablename__ = "security_ping_http"
        id: int

        @GET
        def status(self):
            return {"ok": True}

    app = Stackemic("security-http", stacks=[Stack(Ping)], database=testing_database_for([Ping]))
    client = TestClient(app.app)
    path = next(
        route.path
        for route in app.config.routes
        if route.owner == "Ping" and route.method_name == "status"
    )

    response = client.get(path)
    assert response.status_code in (401, 403)


@pytest.mark.integration
def test_ws_requires_auth_by_default():
    class Ping(Stack(BaseModel)):
        __tablename__ = "security_ping_ws"

        @WEBSOCKET("/ws")
        async def ws(self, websocket):
            await websocket.accept()
            await websocket.send_json({"ok": True})
            await websocket.close()

    app = Stackemic("security-ws", stacks=[Ping], database=testing_database_for([Ping]))
    client = TestClient(app.app)

    with pytest.raises(Exception):
        with client.websocket_connect("/security_ping_ws/ws") as ws:
            ws.receive_json()


@pytest.mark.integration
def test_ws_runs_policy_lifecycle_when_enabled():
    stages: list[str] = []

    def events_policy(stage, spec, payload):
        stages.append(str(stage))

    def auth_policy(spec, request, config):
        return None

    class Ping(Stack(BaseModel)):
        __tablename__ = "security_ping_ws_policy"

        @WEBSOCKET("/ws")
        async def ws(self, websocket):
            await websocket.accept()
            await websocket.send_json({"ok": True})
            await websocket.close()

    app = Stackemic(
        "security-ws-policies",
        stacks=[Ping],
        database=testing_database_for([Ping]),
        policy_defaults={"events": {"enabled": True}},
        auth_policy=auth_policy,
        events_policy=events_policy,
    )
    client = TestClient(app.app)

    with client.websocket_connect("/security_ping_ws_policy/ws") as ws:
        assert ws.receive_json() == {"ok": True}

    assert "pre" in stages
    assert "post" in stages


@pytest.mark.integration
def test_get_body_is_rejected():
    class Item(BaseModel):
        __tablename__ = "security_get_body"
        id: int

        @GET
        def list(self):
            return {"ok": True}

    app = Stackemic(
        "security-get-body", stacks=[Stack(Item)], database=testing_database_for([Item])
    )
    client = TestClient(app.app)
    path = next(
        route.path
        for route in app.config.routes
        if route.owner == "Item" and route.method_name == "list"
    )

    response = client.request("GET", path, json={"x": 1})
    assert response.status_code == 422
    assert response.json().get("detail", {}).get("code") == "body_not_allowed"


@pytest.mark.integration
def test_json_payload_size_is_capped_before_parse():
    class Item(Stack(BaseModel)):
        __tablename__ = "security_payload_size"

        @POST
        def create(self, payload):
            return {"payload": payload}

    app = Stackemic(
        "security-payload-size",
        stacks=[Item],
        database=testing_database_for([Item]),
        policy_defaults={"auth": {"enabled": False}},
    )
    client = TestClient(app.app)

    oversized = {"payload": "x" * (1024 * 1024 + 32)}
    response = client.post("/security_payload_size/create", json=oversized)
    assert response.status_code == 413
    assert response.json().get("detail", {}).get("code") == "payload_too_large"


def _iter_chunks(*chunks: bytes):
    for chunk in chunks:
        yield chunk


@pytest.mark.integration
def test_chunked_json_payload_size_is_capped_without_content_length():
    class Item(Stack(BaseModel)):
        __tablename__ = "security_payload_chunked_size"

        @POST
        def create(self, payload):
            return {"payload": payload}

    app = Stackemic(
        "security-payload-chunked-size",
        stacks=[Item],
        database=testing_database_for([Item]),
        policy_defaults={"auth": {"enabled": False}},
    )
    client = TestClient(app.app)

    oversized_body = b"x" * (1024 * 1024 + 64)
    response = client.request(
        "POST",
        "/security_payload_chunked_size/create",
        content=_iter_chunks(b'{"payload":"', oversized_body, b'"}'),
        headers={
            "content-type": "application/json",
            "transfer-encoding": "chunked",
        },
    )
    assert response.status_code == 413
    assert response.json().get("detail", {}).get("code") == "payload_too_large"


@pytest.mark.integration
def test_get_chunked_body_is_rejected_without_content_length():
    class Item(Stack(BaseModel)):
        __tablename__ = "security_get_chunked_body"

        @GET
        def list(self):
            return {"ok": True}

    app = Stackemic(
        "security-get-chunked-body",
        stacks=[Item],
        database=testing_database_for([Item]),
        policy_defaults={"auth": {"enabled": False}},
    )
    client = TestClient(app.app)

    response = client.request(
        "GET",
        "/security_get_chunked_body/list",
        content=_iter_chunks(b'{"unexpected": true}'),
        headers={
            "content-type": "application/json",
            "transfer-encoding": "chunked",
        },
    )
    assert response.status_code == 422
    assert response.json().get("detail", {}).get("code") == "body_not_allowed"


@pytest.mark.integration
def test_ws_pre_policy_denial_runs_error_stage():
    stages: list[str] = []
    called = {"handler": False}

    def events_policy(stage, spec, payload):
        stages.append(str(stage))

    def auth_policy(spec, request, config):
        raise PermissionDeniedError("Denied for test")

    class Ping(Stack(BaseModel)):
        __tablename__ = "security_ws_predeny"

        @WEBSOCKET("/ws")
        async def ws(self, websocket):
            called["handler"] = True
            await websocket.accept()
            await websocket.close()

    app = Stackemic(
        "security-ws-predeny-error-stage",
        stacks=[Ping],
        database=testing_database_for([Ping]),
        auth_policy=auth_policy,
        events_policy=events_policy,
    )
    client = TestClient(app.app)

    with pytest.raises(Exception):
        with client.websocket_connect("/security_ws_predeny/ws"):
            pass

    assert called["handler"] is False
    assert "error" in stages


SECURITY_HEADER_NAMES = {
    "x-content-type-options",
    "referrer-policy",
    "permissions-policy",
    "x-frame-options",
    "cross-origin-opener-policy",
    "cross-origin-resource-policy",
    "content-security-policy",
    "strict-transport-security",
}


def _media_app(name: str, **options):
    class Media(Stack(BaseModel)):
        __tablename__ = name

        @GET
        def thumbnail(self) -> DownloadFile:
            return DownloadFile.from_bytes(
                b"\x89PNG\r\n\x1a\n", filename="thumbnail.png", media_type="image/png", inline=True
            )

    return Stackemic(
        name.replace("_", "-"),
        stacks=[Media],
        database=testing_database_for([Media]),
        policy_defaults={"auth": {"enabled": False}},
        **options,
    )


def _security_headers(response) -> dict[str, str]:
    return {
        name.lower(): value
        for name, value in response.headers.items()
        if name.lower() in SECURITY_HEADER_NAMES or name.lower() == "server"
    }


@pytest.mark.integration
def test_security_headers_are_exactly_the_documented_set():
    app = _media_app("security_default_headers")
    with TestClient(app.app) as client:
        response = client.get("/security_default_headers/thumbnail")

    assert response.status_code == 200
    assert _security_headers(response) == {
        "x-content-type-options": "nosniff",
        "referrer-policy": "strict-origin-when-cross-origin",
        "permissions-policy": "geolocation=(), microphone=(), camera=()",
        "x-frame-options": "DENY",
        "cross-origin-opener-policy": "same-origin",
        "cross-origin-resource-policy": "same-origin",
        "content-security-policy": "default-src 'self'; frame-ancestors 'none'; base-uri 'self'",
        "strict-transport-security": "max-age=31536000; includeSubDomains",
    }
    assert all(len(response.headers.get_list(name)) == 1 for name in SECURITY_HEADER_NAMES)


@pytest.mark.integration
def test_cors_application_lets_other_origins_embed_its_resources():
    app = _media_app(
        "security_cors_media",
        cors={"allow_origins": ["http://localhost:3000"], "allow_methods": ["GET"]},
    )
    with TestClient(app.app) as client:
        response = client.get(
            "/security_cors_media/thumbnail", headers={"Origin": "http://localhost:3000"}
        )

    assert response.status_code == 200
    assert response.headers["content-type"] == "image/png"
    assert response.headers["access-control-allow-origin"] == "http://localhost:3000"
    assert response.headers.get_list("cross-origin-resource-policy") == ["cross-origin"]


@pytest.mark.integration
def test_explicit_secure_headers_plugin_replaces_the_default():
    app = _media_app(
        "security_explicit_plugin",
        cors={"allow_origins": ["http://localhost:3000"]},
        plugins=[SecureHeaders({"cross_origin_resource_policy": "same-site"})],
    )
    with TestClient(app.app) as client:
        response = client.get("/security_explicit_plugin/thumbnail")

    assert response.headers.get_list("cross-origin-resource-policy") == ["same-site"]
    assert response.headers["x-frame-options"] == "DENY"


@pytest.mark.integration
def test_disabled_secure_headers_plugin_sends_no_security_header():
    app = _media_app("security_disabled_plugin", disabled_plugins=[SecureHeaders()])
    with TestClient(app.app) as client:
        response = client.get("/security_disabled_plugin/thumbnail")

    assert response.status_code == 200
    assert _security_headers(response) == {}
