import pytest
from stackemic import GET, POST, STREAM, UPDATE, BaseModel
from stackemic.core.execution.policies.normalize import normalize_policies


def test_decorator_dual_syntax_and_options():
    class Decorated(BaseModel):
        @GET
        def basic(self):
            return None

        @STREAM
        @POST(
            "create",
            events=True,
            audit=True,
            cache_ttl=300,
            permissions=["admin"],
            validation=False,
        )
        async def make(self):
            return None

        @UPDATE("revise")
        def update_op(self):  # UPDATE should map to PUT
            return None

        # Bare decorator with options (no custom route)
        @GET()
        async def list_items(self):
            return None

        @POST("activate", autostart="worker")
        def activate(self):
            return None

    http = Decorated.get_config()["http_methods"]

    # Bare decorator leaves route as None (Stack uses method name fallback)
    assert http["basic"]["http_method"] == "GET"
    assert http["basic"]["route"] is None  # Stack decides based on method name

    # Parameterized decorator captures route + options
    spec = http["make"]
    assert spec["http_method"] == "POST"
    assert spec["route"] == "create"
    assert spec["is_async"] is True
    assert spec["stream"] is True
    assert "bulk" not in spec
    assert spec["cache_ttl"] == 300
    assert spec["policies"]["events"]["enabled"] is True
    assert spec["policies"]["audit"]["enabled"] is True
    assert spec["policies"]["auth"]["permissions"] == ["admin"]
    assert spec["policies"]["validation"]["enabled"] is False

    # UPDATE maps to PUT
    assert http["update_op"]["http_method"] == "PUT"
    assert http["update_op"]["route"] == "revise"

    # Bare-with-options leaves route as None and applies options
    bare_opt = http["list_items"]
    assert bare_opt["route"] is None  # Stack decides based on method name
    assert bare_opt["is_async"] is True
    assert "bulk" not in bare_opt

    assert http["activate"]["autostart"] == ("worker",)


def test_decorator_rejects_invalid_autostart_services():
    with pytest.raises(TypeError, match="autostart must be"):

        class InvalidType(BaseModel):
            @POST(autostart=True)
            def create(self):
                return None

    with pytest.raises(ValueError, match="non-empty"):

        class InvalidName(BaseModel):
            @POST(autostart=" ")
            def create(self):
                return None


def test_decorator_normalizes_boolean_idempotency_policy():
    class IdempotentCreate(BaseModel):
        @POST("create", idempotency=True)
        def create(self, value: str):
            return value

    policy = IdempotentCreate.get_config()["http_methods"]["create"]["policies"]

    assert policy["idempotency"] == {"enabled": True}


def test_plugin_owned_endpoint_options_record_declaration_ownership():
    class PluginOwnedEndpoint(BaseModel):
        @POST(
            "create",
            auth=True,
            events=True,
            audit=True,
            rate_limit="10/min",
            idempotency=True,
            autostart="scheduler",
        )
        def create(self, value: str):
            return value

    usages = getattr(PluginOwnedEndpoint.__dict__["create"], "_stackemic_plugin_usages")

    assert {(usage.plugin, usage.kind) for usage in usages} == {
        ("idempotency", "endpoint-policy"),
    }


def test_decorator_normalizes_scoped_idempotency_mapping():
    class TenantCreate(BaseModel):
        @POST(
            "create",
            idempotency={"scope": "tenant", "ttl_seconds": 300},
        )
        def create(self, value: str):
            return value

    policy = TenantCreate.get_config()["http_methods"]["create"]["policies"]

    assert policy["idempotency"] == {
        "enabled": True,
        "scope": "tenant",
        "ttl_seconds": 300,
    }


@pytest.mark.parametrize("value", ["tenant", [], ["tenant"], 1])
def test_decorator_rejects_invalid_idempotency_shapes(value):
    with pytest.raises((TypeError, ValueError), match="idempotency"):

        class InvalidIdempotency(BaseModel):
            @POST("create", idempotency=value)
            def create(self, value: str):
                return value


def test_decorator_rejects_idempotency_on_stream_routes():
    with pytest.raises(ValueError, match="idempotency.*stream"):

        class StreamingIdempotency(BaseModel):
            @STREAM
            @POST("create", idempotency=True)
            def create(self, value: str):
                yield value


def test_decorator_rejects_removed_bulk_option():
    with pytest.raises(TypeError, match="bulk"):

        class RemovedBulkOption(BaseModel):
            @POST("create", bulk=True)
            def create(self, value: str):
                return value


@pytest.mark.parametrize("ttl_seconds", [True, "60", 0, -1, float("inf"), float("nan")])
def test_decorator_rejects_invalid_idempotency_ttl(ttl_seconds):
    with pytest.raises((TypeError, ValueError), match="idempotency.ttl_seconds"):

        class InvalidIdempotencyTtl(BaseModel):
            @POST("create", idempotency={"ttl_seconds": ttl_seconds})
            def create(self, value: str):
                return value


def test_decorator_allows_path_params_in_route():
    # Routes with slashes/templated params are allowed
    class OkRoute(BaseModel):
        @GET("good/{id}")
        def x(self, id: str):  # type: ignore
            return None

    http = OkRoute.get_config()["http_methods"]
    assert http["x"]["route"] == "good/{id}"


def test_route_role_keyword_is_refused():
    with pytest.raises(TypeError, match="role"):
        GET(role="admin")


@pytest.mark.parametrize("key", ["role", "roles", "require_all_roles", "permission"])
def test_auth_role_keys_are_refused(key):
    with pytest.raises(ValueError, match="auth has no"):
        normalize_policies({"auth": {key: "admin"}})


def test_auth_shorthand_names_permissions():
    assert normalize_policies({"auth": "items.read"})["auth"]["permissions"] == ["items.read"]


@pytest.mark.parametrize(
    ("value", "permissions"),
    [
        (True, None),
        ("items.read", ["items.read"]),
        (["items.read"], ["items.read"]),
        (("items.read",), ["items.read"]),
        ({"items.read"}, ["items.read"]),
        (frozenset({"items.read"}), ["items.read"]),
    ],
)
def test_auth_shorthand_requires_authentication(value, permissions):
    """The value says "required" itself, so a public layer below cannot open the route."""
    auth = normalize_policies({"auth": value})["auth"]

    assert auth["enabled"] is True
    assert auth["required"] is True
    assert auth.get("permissions") == permissions


def test_auth_false_and_mappings_keep_only_the_keys_that_they_have():
    assert normalize_policies({"auth": False}) == {"auth": {"enabled": False}}
    assert normalize_policies({"auth": {"permissions": ["items.read"]}}) == {
        "auth": {"enabled": True, "permissions": ["items.read"]}
    }
