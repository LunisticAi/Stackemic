"""Tests for OpenAPI documentation enhancements."""

from __future__ import annotations

from stackemic import BaseModel
from stackemic.core.models.decorators import (
    GET,
    POST,
    EndpointDoc,
    ExternalDocs,
)


class TestExternalDocs:
    """Tests for ExternalDocs dataclass."""

    def test_create_with_url_only(self):
        """Should create with just URL."""
        docs = ExternalDocs(url="https://example.com/docs")
        assert docs.url == "https://example.com/docs"
        assert docs.description == ""

    def test_create_with_description(self):
        """Should create with URL and description."""
        docs = ExternalDocs(
            url="https://example.com/docs",
            description="Full API reference",
        )
        assert docs.url == "https://example.com/docs"
        assert docs.description == "Full API reference"

    def test_to_dict_with_url_only(self):
        """to_dict should only include url when no description."""
        docs = ExternalDocs(url="https://example.com")
        d = docs.to_dict()
        assert d == {"url": "https://example.com"}
        assert "description" not in d

    def test_to_dict_with_description(self):
        """to_dict should include description when provided."""
        docs = ExternalDocs(url="https://example.com", description="More info")
        d = docs.to_dict()
        assert d == {"url": "https://example.com", "description": "More info"}


class TestEndpointDoc:
    """Tests for enhanced EndpointDoc dataclass."""

    def test_basic_fields(self):
        """Should have basic fields."""
        doc = EndpointDoc(
            summary="Get all users",
            description="Returns a list of all users",
            tags=["users"],
        )
        assert doc.summary == "Get all users"
        assert doc.description == "Returns a list of all users"
        assert doc.tags == ["users"]

    def test_request_response_descriptions(self):
        """Should support request/response descriptions."""
        doc = EndpointDoc(
            summary="Create user",
            request_body_description="User data to create",
            response_description="The created user object",
        )
        assert doc.request_body_description == "User data to create"
        assert doc.response_description == "The created user object"

    def test_deprecated_field(self):
        """Should support deprecated flag."""
        doc = EndpointDoc(summary="Old endpoint", deprecated=True)
        assert doc.deprecated is True

        doc2 = EndpointDoc(summary="New endpoint")
        assert doc2.deprecated is False

    def test_operation_id(self):
        """Should support custom operation ID."""
        doc = EndpointDoc(
            summary="Get user",
            operation_id="getUserById",
        )
        assert doc.operation_id == "getUserById"

    def test_external_docs(self):
        """Should support external docs."""
        external = ExternalDocs(
            url="https://api.example.com/docs/users",
            description="User management docs",
        )
        doc = EndpointDoc(
            summary="User operations",
            external_docs=external,
        )
        assert doc.external_docs is not None
        assert doc.external_docs.url == "https://api.example.com/docs/users"

    def test_to_dict_includes_all_fields(self):
        """to_dict should include all fields."""
        external = ExternalDocs(url="https://example.com")
        doc = EndpointDoc(
            summary="Test",
            description="Test description",
            tags=["test"],
            request_body_description="Body desc",
            response_description="Response desc",
            examples=["example1"],
            deprecated=True,
            operation_id="testOp",
            external_docs=external,
            returns="string",
            extra={"custom": "value"},
        )

        d = doc.to_dict()
        assert d["summary"] == "Test"
        assert d["description"] == "Test description"
        assert d["tags"] == ["test"]
        assert d["request_body_description"] == "Body desc"
        assert d["response_description"] == "Response desc"
        assert d["examples"] == ["example1"]
        assert d["deprecated"] is True
        assert d["operation_id"] == "testOp"
        assert d["external_docs"] == {"url": "https://example.com"}
        assert d["returns"] == "string"
        assert d["extra"] == {"custom": "value"}


class TestDecoratorDocumentation:
    """Tests for decorator documentation fields."""

    def test_get_with_summary(self):
        """@GET should accept summary."""

        class TestModel(BaseModel):
            @GET(summary="List all items")
            def get(self) -> list[object]:
                return []

        methods = TestModel.get_config()["http_methods"]
        assert methods["get"]["doc"]["summary"] == "List all items"

    def test_post_with_request_body_description(self):
        """@POST should accept request_body_description."""

        class TestModel(BaseModel):
            @POST(
                summary="Create item",
                request_body_description="Item data to create",
            )
            def post(self, name: str) -> dict[str, str]:
                return {"name": name}

        methods = TestModel.get_config()["http_methods"]
        doc = methods["post"]["doc"]
        assert doc["request_body_description"] == "Item data to create"

    def test_deprecated_endpoint(self):
        """Should mark endpoint as deprecated."""

        class TestModel(BaseModel):
            @GET(summary="Old endpoint", deprecated=True)
            def deprecated_route(self) -> list[object]:
                return []

        methods = TestModel.get_config()["http_methods"]
        assert methods["deprecated_route"]["doc"]["deprecated"] is True

    def test_custom_operation_id(self):
        """Should set custom operation ID."""

        class TestModel(BaseModel):
            @GET(operation_id="listAllUsers")
            def get(self) -> list[object]:
                return []

        methods = TestModel.get_config()["http_methods"]
        assert methods["get"]["doc"]["operation_id"] == "listAllUsers"

    def test_external_docs_as_dict(self):
        """Should accept external_docs as dict."""

        class TestModel(BaseModel):
            @GET(
                summary="Get items",
                external_docs={"url": "https://docs.example.com"},
            )
            def get(self) -> list[object]:
                return []

        methods = TestModel.get_config()["http_methods"]
        doc = methods["get"]["doc"]
        assert doc["external_docs"] == {"url": "https://docs.example.com"}

    def test_external_docs_as_object(self):
        """Should accept external_docs as ExternalDocs object."""
        external = ExternalDocs(
            url="https://docs.example.com/api",
            description="API Reference",
        )

        class TestModel(BaseModel):
            @GET(summary="Get items", external_docs=external)
            def get(self) -> list[object]:
                return []

        methods = TestModel.get_config()["http_methods"]
        doc = methods["get"]["doc"]
        assert doc["external_docs"]["url"] == "https://docs.example.com/api"
        assert doc["external_docs"]["description"] == "API Reference"

    def test_full_documentation(self):
        """Should support all documentation fields together."""

        class TestModel(BaseModel):
            @POST(
                summary="Create a new user",
                description="Creates a new user in the system with the provided data.",
                tags=["users", "admin"],
                request_body_description="User registration data",
                response_description="The newly created user",
                deprecated=False,
                operation_id="createNewUser",
            )
            def post(self, email: str, name: str) -> dict[str, str]:
                return {"email": email, "name": name}

        methods = TestModel.get_config()["http_methods"]
        doc = methods["post"]["doc"]

        assert doc["summary"] == "Create a new user"
        assert "Creates a new user" in doc["description"]
        assert doc["tags"] == ["users", "admin"]
        assert doc["request_body_description"] == "User registration data"
        assert doc["response_description"] == "The newly created user"
        assert doc["deprecated"] is False
        assert doc["operation_id"] == "createNewUser"


class TestDocObjectUsage:
    """Tests for using EndpointDoc object directly."""

    def test_doc_object_in_decorator(self):
        """Should accept EndpointDoc object."""
        doc = EndpointDoc(
            summary="Get user by ID",
            description="Retrieves a single user by their unique identifier",
            tags=["users"],
            response_description="User object",
        )

        class TestModel(BaseModel):
            @GET(doc=doc)
            def get_user(self, id: str) -> dict[str, str]:
                return {"id": id}

        methods = TestModel.get_config()["http_methods"]
        result = methods["get_user"]["doc"]

        assert result["summary"] == "Get user by ID"
        assert result["tags"] == ["users"]
        assert result["response_description"] == "User object"

    def test_doc_dict_in_decorator(self):
        """Should accept doc as plain dict."""

        class TestModel(BaseModel):
            @GET(
                doc={
                    "summary": "List items",
                    "tags": ["items"],
                    "deprecated": True,
                }
            )
            def get(self) -> list[object]:
                return []

        methods = TestModel.get_config()["http_methods"]
        result = methods["get"]["doc"]

        assert result["summary"] == "List items"
        assert result["tags"] == ["items"]
        assert result["deprecated"] is True
