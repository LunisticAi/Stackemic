from __future__ import annotations

import json
import tempfile
from pathlib import Path

import pytest
from stackemic import Stack, Stackemic
from stackemic.runtime.codegen.artifacts.client_generation.generator import (
    ClientGenerationOptions,
    generate_typescript,
)
from stackemic.tooling.testing.helpers import testing_database_for

from ._helpers import materialize_runtime_artifacts


def create_test_stack_model():
    from stackemic import GET, POST, BaseModel

    class TestStack(BaseModel):
        __tablename__ = "simple_test_table"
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


def test_end_to_end_client_generation(monkeypatch) -> None:
    """Generate a complete JS client from Python models."""

    with tempfile.TemporaryDirectory() as tmpdir:
        tmpdir = Path(tmpdir)
        cache_root = tmpdir / "cache"
        cache_root.mkdir(parents=True, exist_ok=True)

        monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(cache_root))

        TestStack = create_test_stack_model()
        from stackemic import GET, POST, BaseModel

        class ExplicitRouteStack(BaseModel):
            __tablename__ = "test_explicit_stack"
            __route__ = "test-explicit"
            id: int

            @POST("resolve")
            def resolve(self, value: int) -> dict[str, int]:
                return {"value": value}

            @GET("")
            def list(self) -> list[dict[str, object]]:
                return []

        stack_factory = Stackemic(
            "test-project",
            stacks=[Stack(TestStack), Stack(ExplicitRouteStack)],
            prefix="/api",
            runtime_tools="dev",
            project_root=Path.cwd().resolve(),
            database=testing_database_for([TestStack, ExplicitRouteStack]),
        )
        artifacts_file = materialize_runtime_artifacts(stack_factory)
        cache_dir = artifacts_file.parent
        assert artifacts_file.exists(), "Artifacts file should be generated"

        with open(artifacts_file, "r", encoding="utf-8") as f:
            artifacts = json.load(f)

        assert "stacks" in artifacts, "Artifacts should contain stacks"
        stacks = artifacts["stacks"]
        stack_info = next((v for v in stacks.values() if v.get("model_name") == "TestStack"), None)
        assert stack_info, "TestStack should be in stacks"
        assert "methods" in stack_info, "Stack should have methods"

        sibling_stack_info = next(
            (v for v in stacks.values() if v.get("model_name") == "ExplicitRouteStack"),
            None,
        )
        assert sibling_stack_info, "ExplicitRouteStack should be in stacks"
        assert "methods" in sibling_stack_info, "ExplicitRouteStack should have methods"
        sibling_route_names = set(sibling_stack_info["methods"].keys())
        assert sibling_route_names == {"list", "resolve"}

        with open(cache_dir / "router.json", "r", encoding="utf-8") as handle:
            router_data = json.load(handle)
        primary_methods = router_data.get("primary", {}).get("methods", {})
        assert "list" in primary_methods, "Router should have list method"
        assert "create" in primary_methods, "Router should have create method"
        assert "get" in primary_methods, "Router should have get method"

        list_method = primary_methods["list"]
        assert list_method["http_method"] == "GET"
        assert list_method["path"].endswith("/test"), (
            f"Expected path to end with /test, got {list_method['path']}"
        )
        assert "list" in list_method.get("operation_id", "list")

        openapi_path = cache_dir / "openapi.json"
        openapi = {}
        if openapi_path.exists():
            with open(openapi_path, "r", encoding="utf-8") as handle:
                openapi = json.load(handle)
        assert "/api/test" in openapi.get("paths", {}), "OpenAPI should contain /api/test"
        assert "/api/test/{id}" in openapi.get("paths", {}), "OpenAPI should contain /api/test/{id}"

        output_dir = tmpdir / "generated"
        output_dir.mkdir(exist_ok=True)
        options = ClientGenerationOptions(
            base_url="/api",
            emit_openapi_json=False,
            emit_router_json=False,
        )

        manifest = {
            "application": artifacts["application"],
            "applications": artifacts["applications"],
            "base_url": "/api",
        }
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

        assert summary["artifacts"], "Generation summary should include artifacts path"
        client_artifacts_path = Path(summary["artifacts"])
        assert client_artifacts_path.exists(), "Generated artifacts should exist"

        with open(client_artifacts_path, "r", encoding="utf-8") as f:
            client_artifacts = json.load(f)

        stacks_entry = next(
            (v for v in client_artifacts["stacks"].values() if v.get("model_name") == "TestStack"),
            None,
        )
        assert stacks_entry, "TestStack should be in generated client stack artifacts"
        stack_methods = stacks_entry["methods"]
        assert stack_methods["list"]["http_method"] == "GET"
        assert str(stack_methods["list"]["openapi_path"]).endswith("/test"), (
            f"Expected openapi_path to end with /test, got {stack_methods['list']['openapi_path']}"
        )
        assert (
            stack_methods["list"].get("endpoint_id") is None
            or "list" in stack_methods["list"]["endpoint_id"]
        )

        sibling_stacks_entry = next(
            (
                v
                for v in client_artifacts["stacks"].values()
                if v.get("model_name") == "ExplicitRouteStack"
            ),
            None,
        )
        assert sibling_stacks_entry, (
            "ExplicitRouteStack should be in generated client stack artifacts"
        )
        sibling_stack_methods = sibling_stacks_entry["methods"]
        assert set(sibling_stack_methods.keys()) == {"list", "resolve"}

        # Regression check: same-path GET and POST must both be present in endpoint map
        endpoints_payload = client_artifacts.get("endpoints", {})
        _assert_client_stacks_reference_existing_endpoints(client_artifacts, "TestStack")

        endpoint_methods = [
            entry.get("method")
            for entry in endpoints_payload.values()
            if str(entry.get("path")).rstrip("/") == "/api/test"
            and str(entry.get("path")).startswith("/api")
        ]
        assert set(m.upper() for m in endpoint_methods) == {"GET", "POST"}
        stacks_entry = next(
            (v for v in client_artifacts["stacks"].values() if v.get("model_name") == "TestStack"),
            None,
        )
        assert stacks_entry, "TestStack should be in generated client stack artifacts"
        stack_methods = stacks_entry["methods"]
        assert stack_methods["list"]["endpoint_id"] in endpoints_payload
        assert stack_methods["create"]["endpoint_id"] in endpoints_payload

        sibling_stacks_entry = next(
            (
                v
                for v in client_artifacts["stacks"].values()
                if v.get("model_name") == "ExplicitRouteStack"
            ),
            None,
        )
        assert sibling_stacks_entry, (
            "ExplicitRouteStack should be in generated client stack artifacts"
        )
        sibling_stack_methods = sibling_stacks_entry["methods"]

        for method_name in ["list", "resolve"]:
            assert method_name in sibling_stack_methods
            endpoint_id = sibling_stack_methods[method_name]["endpoint_id"]
            assert endpoint_id in endpoints_payload

        assert sibling_stack_methods["resolve"]["http_method"] == "POST"


def _assert_client_stacks_reference_existing_endpoints(
    client_artifacts: dict[str, object],
    model_name: str,
) -> None:
    endpoints_payload = client_artifacts.get("endpoints", {})
    assert isinstance(endpoints_payload, dict), "endpoints_payload must be a dict"
    assert endpoints_payload, "endpoints_payload must contain at least one endpoint"

    stacks = client_artifacts.get("stacks")
    assert isinstance(stacks, dict), "stacks must be a dict"
    stack_entry = next(
        (v for v in stacks.values() if isinstance(v, dict) and v.get("model_name") == model_name),
        None,
    )
    assert stack_entry, f"Client stack {model_name} should be present"

    methods = stack_entry.get("methods")
    assert isinstance(methods, dict), f"Stack {model_name} methods must be a dict"
    for method_name, method_cfg in methods.items():
        assert isinstance(method_cfg, dict), f"Method {method_name} must be a dict"
        endpoint_id = method_cfg.get("endpoint_id")
        assert isinstance(endpoint_id, str), f"Method {method_name} missing endpoint_id"
        assert endpoint_id in endpoints_payload, (
            f"Method {method_name} for stack {model_name} references missing endpoint_id: {endpoint_id}"
        )


def test_multiple_stacks_generation(monkeypatch) -> None:
    from stackemic import GET, POST, BaseModel

    with tempfile.TemporaryDirectory() as tmpdir:
        tmpdir = Path(tmpdir)

        class Users(BaseModel):
            __tablename__ = "simple_users"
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
            __tablename__ = "simple_posts"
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
            runtime_tools="dev",
            project_root=Path.cwd().resolve(),
            database=testing_database_for([Users, Posts]),
        )
        cache_dir = materialize_runtime_artifacts(stack_factory).parent
        with open(cache_dir / "stackemic.artifacts.json", "r", encoding="utf-8") as f:
            artifacts = json.load(f)

        stacks = artifacts["stacks"]
        users = next((v for v in stacks.values() if v.get("model_name") == "Users"), None)
        posts = next((v for v in stacks.values() if v.get("model_name") == "Posts"), None)
        assert users, "Users stack should be present"
        assert posts, "Posts stack should be present"
        assert len(users.get("methods", {})) == 2
        assert len(posts.get("methods", {})) == 2


def test_stack_with_parameters(monkeypatch):
    from stackemic import GET, BaseModel

    with tempfile.TemporaryDirectory() as tmpdir:
        tmpdir = Path(tmpdir)

        class Messages(BaseModel):
            __tablename__ = "simple_messages"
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
            runtime_tools="dev",
            project_root=Path.cwd().resolve(),
            database=testing_database_for([Messages]),
        )
        cache_dir = materialize_runtime_artifacts(stack_factory).parent
        with open(cache_dir / "stackemic.artifacts.json", "r", encoding="utf-8") as f:
            json.load(f)

        openapi = {}
        openapi_path = cache_dir / "openapi.json"
        if openapi_path.exists():
            with open(openapi_path, "r", encoding="utf-8") as handle:
                openapi = json.load(handle)
        assert "/api/messages" in openapi["paths"]
        list_operation = openapi["paths"]["/api/messages"]["get"]
        params = list_operation.get("parameters", [])
        assert params, "Expected query parameters for messages list"


def test_corrupted_client_artifacts_fail_integrity_assertions():
    broken_artifacts = {
        "endpoints": {
            "GET /api/messages:list": {
                "id": "GET /api/messages:list",
                "path": "/api/messages",
                "method": "GET",
                "http_method": "GET",
                "operation_id": None,
                "openapi_path": "/api/messages",
            }
        },
        "stacks": {
            "Messages": {
                "model_name": "Messages",
                "methods": {
                    "list": {"endpoint_id": "MISSING_ENDPOINT"},
                },
            }
        },
    }

    with pytest.raises(AssertionError, match="references missing endpoint_id"):
        _assert_client_stacks_reference_existing_endpoints(broken_artifacts, "Messages")
