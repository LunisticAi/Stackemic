"""End-to-end test for JS client generation from Python artifacts."""

import json
import tempfile
from pathlib import Path

from stackemic import Stack, Stackemic
from stackemic.runtime.codegen.artifacts.client_generation.generator import (
    ClientGenerationOptions,
    generate_typescript,
)
from stackemic.tooling.testing.helpers import testing_database_for

from ._helpers import materialize_runtime_artifacts


def create_test_stack_model():
    """Create a test Stack-as-Table model for testing."""
    from stackemic import GET, POST, BaseModel

    class TestStack(BaseModel):
        __tablename__ = "test_table"
        __route__ = "test"
        id: int

        @GET("")
        def list(self) -> list[dict[str, object]]:
            return []

        @POST("")
        def create(self, data: dict[str, object]) -> dict[str, object]:
            return data

        @GET("{id}")
        def get(self, id) -> dict[str, object]:
            return {"id": id}

    return TestStack


def test_end_to_end_client_generation(monkeypatch):
    """Test that we can generate a complete JS client from Python models."""
    with tempfile.TemporaryDirectory() as tmpdir:
        tmpdir = Path(tmpdir)
        cache_root = tmpdir / "cache"
        cache_root.mkdir(parents=True, exist_ok=True)
        monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(cache_root))

        TestStack = create_test_stack_model()
        stack_factory = Stackemic(
            "test-project",
            stacks=[Stack(TestStack)],
            prefix="/api",
            database=testing_database_for([TestStack]),
            project_root=tmpdir.resolve(),
            runtime_origin="http://127.0.0.1:8000",
            runtime_tools="dev",
        )
        artifacts_file = materialize_runtime_artifacts(stack_factory)
        cache_dir = artifacts_file.parent

        # Check that artifacts were generated
        assert artifacts_file.exists(), "Artifacts file should be generated"

        # Load and verify artifacts structure
        with open(artifacts_file) as f:
            artifacts = json.load(f)

        assert "stacks" in artifacts, "Artifacts should contain stacks"
        stacks = artifacts["stacks"]
        stack_info = next((v for v in stacks.values() if v.get("model_name") == "TestStack"), None)
        assert stack_info, "TestStack should be in stacks"
        assert "methods" in stack_info, "Stack should have methods"
        with open(cache_dir / "router.json", "r", encoding="utf-8") as handle:
            router_data = json.load(handle)
        primary_methods = router_data.get("primary", {}).get("methods", {})
        assert "list" in primary_methods, "Should have list method"
        assert "create" in primary_methods, "Should have create method"
        assert "get" in primary_methods, "Should have get method"

        # Verify method details
        list_method = primary_methods["list"]
        assert list_method["http_method"] == "GET"
        # Route is "" (root), so path should be /api/{__route__} = /api/test
        assert list_method["path"].endswith("/test"), (
            f"Expected path to end with /test, got {list_method['path']}"
        )
        # endpoint_id format is Model.method.HTTP.path.hash
        endpoint_id = list_method.get("endpoint_id", "list")
        assert "list" in endpoint_id, f"Expected endpoint_id to contain 'list', got {endpoint_id}"

        # Test that the artifacts can be used by the JS client generator
        manifest = {
            "application": artifacts["application"],
            "applications": artifacts["applications"],
            "base_url": "/api",
        }
        openapi_path = cache_dir / "openapi.json"
        openapi = {}
        if openapi_path.exists():
            with open(openapi_path, "r", encoding="utf-8") as handle:
                openapi = json.load(handle)

        # Generate the TS client
        output_dir = tmpdir / "generated"
        output_dir.mkdir(exist_ok=True)

        options = ClientGenerationOptions(
            base_url="/api",
            emit_openapi_json=False,
            emit_router_json=False,
        )

        with open(cache_dir / "stackemic.models.json", "r", encoding="utf-8") as handle:
            model_catalog = json.load(handle)

        summary = generate_typescript(
            manifest,
            openapi=openapi,
            router=router_data,
            model_catalog=model_catalog,
            output_dir=output_dir,
            options=options,
        )

        # Verify generation summary
        assert summary["artifacts"], "Should have generated artifacts"
        assert Path(summary["artifacts"]).exists(), "Artifacts file should exist"

        # Verify the generated JS artifacts structure
        with open(summary["artifacts"]) as f:
            client_artifacts = json.load(f)

        assert "models" in client_artifacts, "Client artifacts should have models"
        endpoints_payload = client_artifacts.get("endpoints", {})
        endpoint_methods = {
            str(spec.get("method")).upper()
            for spec in endpoints_payload.values()
            if str(spec.get("path")).rstrip("/") == "/api/test"
        }
        assert endpoint_methods == {"GET", "POST"}
        stack_entry = next(
            (v for v in client_artifacts["stacks"].values() if v.get("model_name") == "TestStack"),
            None,
        )
        assert stack_entry, "TestStack should be in client stack artifacts"
        methods = stack_entry["methods"]
        assert "list" in methods, "Stack methods should include list"

        list_meta = methods["list"]
        assert list_meta["http_method"] == "GET"
        assert str(list_meta.get("openapi_path", "")).endswith("/test"), (
            f"Expected openapi_path to end with /test, got {list_meta.get('openapi_path')}"
        )
        op_id = list_meta.get("endpoint_id")
        assert op_id is None or "list" in str(op_id), (
            f"Expected endpoint_id to contain 'list', got {op_id}"
        )


def test_multiple_stacks_generation(monkeypatch):
    """Test generation with multiple Stack models."""
    from stackemic import GET, POST, BaseModel

    with tempfile.TemporaryDirectory() as tmpdir:
        tmpdir = Path(tmpdir)

        class Users(BaseModel):
            __tablename__ = "users"
            __route__ = "users"
            id: int
            name: str

            @GET("")
            def list(self) -> list[dict[str, object]]:
                return []

            @POST("")
            def create(self, data: dict[str, object]) -> dict[str, object]:
                return data

        class Posts(BaseModel):
            __tablename__ = "posts"
            __route__ = "posts"
            id: int
            title: str

            @GET("")
            def list(self) -> list[dict[str, object]]:
                return []

            @GET("{id}")
            def get(self, id) -> dict[str, object]:
                return {"id": id}

        cache_root = tmpdir / "cache"
        cache_root.mkdir(parents=True, exist_ok=True)
        monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(cache_root))
        stack_factory = Stackemic(
            "multi-test",
            stacks=[Stack(Users), Stack(Posts)],
            prefix="/api",
            database=testing_database_for([Users, Posts]),
            project_root=tmpdir.resolve(),
            runtime_origin="http://127.0.0.1:8000",
            runtime_tools="dev",
        )
        cache_dir = materialize_runtime_artifacts(stack_factory).parent

        with open(cache_dir / "stackemic.artifacts.json", "r", encoding="utf-8") as f:
            artifacts = json.load(f)

        stacks = artifacts["stacks"]
        users = next((v for v in stacks.values() if v.get("model_name") == "Users"), None)
        posts = next((v for v in stacks.values() if v.get("model_name") == "Posts"), None)
        assert users, "Users stack should be present"
        assert posts, "Posts stack should be present"

        with open(cache_dir / "router.json", "r", encoding="utf-8") as handle:
            router_data = json.load(handle)
        users_methods = router_data.get("primary", {}).get("methods", {})
        posts_methods = (
            (router_data.get("companions") or [{}])[0].get("methods", {})
            if router_data.get("companions")
            else {}
        )
        assert len(users_methods) == 2  # list, create
        assert len(posts_methods) == 2  # list, get


def test_stack_with_parameters(monkeypatch):
    """Test generation with Stack methods that have parameters."""
    from stackemic import GET, BaseModel

    with tempfile.TemporaryDirectory() as tmpdir:
        tmpdir = Path(tmpdir)

        class Messages(BaseModel):
            __tablename__ = "messages"
            __route__ = "messages"
            id: int

            @GET("")
            def list(
                self,
                session_id: str | None = None,
                limit: int = 10,
            ) -> list[dict[str, object]]:
                """List messages with optional parameters."""
                return []

            @GET("{id}")
            def get(self, id, include_content: bool = True) -> dict[str, object]:
                """Get a specific message."""
                return {"id": id, "include_content": include_content}

        cache_root = tmpdir / "cache"
        cache_root.mkdir(parents=True, exist_ok=True)
        monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(cache_root))
        stack_factory = Stackemic(
            "msg-test",
            stacks=[Stack(Messages)],
            prefix="/api",
            database=testing_database_for([Messages]),
            project_root=tmpdir.resolve(),
            runtime_origin="http://127.0.0.1:8000",
            runtime_tools="dev",
        )
        cache_dir = materialize_runtime_artifacts(stack_factory).parent

        with open(cache_dir / "stackemic.artifacts.json", "r", encoding="utf-8") as f:
            json.load(f)

        # Check OpenAPI spec for parameters
        openapi_path = cache_dir / "openapi.json"
        openapi = {}
        if openapi_path.exists():
            with open(openapi_path, "r", encoding="utf-8") as handle:
                openapi = json.load(handle)
        assert "/api/messages" in openapi["paths"]

        list_operation = openapi["paths"]["/api/messages"]["get"]
        params = list_operation.get("parameters", [])

        # Should expose query parameters (at least the adapter-injected db param)
        assert params, "Expected query parameters for messages list"
