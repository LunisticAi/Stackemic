from pathlib import Path

import pytest
from stackemic.tooling.analysis.routes import (
    extract_route_placeholders,
    resolve_application_route_path,
    resolve_route_from_method,
    resolve_static_route_base,
    resolve_static_route_path,
)
from stackemic.tooling.analysis.source_index import index_source

SOURCE = """\
from stackemic import Model, GET

class User(Model):
    __tablename__ = "users"
    id: int

    @GET
    def list(self, id):
        pass

    @GET("")
    def root(self):
        pass

    @GET("/{id}")
    def by_id(self, id):
        pass
"""


def test_route_resolution() -> None:
    facts = index_source(Path("/tmp/routes.py"), SOURCE)
    user = next(m for m in facts.models if m.name == "User")
    list_m = next(m for m in user.methods if m.name == "list")
    root = next(m for m in user.methods if m.name == "root")
    by_id = next(m for m in user.methods if m.name == "by_id")
    bare = next(m for m in user.methods if m.name == "list")
    assert resolve_static_route_base(user) == "users"
    assert resolve_static_route_path(user, list_m).endswith("/list")
    assert resolve_static_route_path(user, root) == "/users"
    assert resolve_static_route_path(user, by_id).endswith("/{id}")
    assert resolve_route_from_method(bare) == "/list"


def test_route_resolution_ignores_non_route_kwargs() -> None:
    source = """\
from stackemic import Model, GET

class User(Model):
    @GET(cache_ttl=5)
    def list(self):
        pass
"""
    facts = index_source(Path("/tmp/routes_kw.py"), source)
    user = next(m for m in facts.models if m.name == "User")
    method = next(m for m in user.methods if m.name == "list")
    assert resolve_route_from_method(method) == "/list"


def test_route_resolution_uses_explicit_route_keyword() -> None:
    source = """\
from stackemic import Model, GET

class User(Model):
    @GET(cache_ttl=5, route="/custom")
    def list(self):
        pass
"""
    facts = index_source(Path("/tmp/routes_explicit.py"), source)
    user = next(m for m in facts.models if m.name == "User")
    method = next(m for m in user.methods if m.name == "list")
    assert resolve_route_from_method(method) == "/custom"


def test_route_placeholder_extraction_ignores_converter_suffix() -> None:
    assert extract_route_placeholders("/models/{model_id:path}/versions/{version_id:int}") == (
        "model_id",
        "version_id",
    )


def test_application_route_path_removes_only_the_configured_transport_prefix() -> None:
    assert (
        resolve_application_route_path("/api/generation/dispatch", "/api") == "/generation/dispatch"
    )
    assert resolve_application_route_path("/api", "/api") == "/"
    assert resolve_application_route_path("/generation/dispatch", "") == ("/generation/dispatch")


def test_application_route_path_rejects_routes_outside_the_transport_prefix() -> None:
    with pytest.raises(ValueError, match="outside base_url"):
        resolve_application_route_path("/api-v2/generation", "/api")
