from __future__ import annotations

import json
from pathlib import Path
from typing import Optional, TypedDict

import pytest
from stackemic import GET, PATCH, POST, BaseModel, Session, Stack
from stackemic.core.stacks.stack import Stack as StackFactory
from stackemic.errors import ValidationError
from stackemic.runtime.codegen.artifacts.client_generation.generator import (
    ClientGenerationOptions,
    generate_typescript,
)
from stackemic.schema import Mapped
from stackemic.tooling.cli import _generate_openapi
from stackemic.tooling.testing.helpers import LifespanTestClient as TestClient

from ._helpers import make_public_app


class Pep604NullableNode(BaseModel):
    __tablename__ = "pep604_nullable_nodes"
    _calls: list[str | None] = []

    class MoveResult(TypedDict):
        dst_parent_id: str | None

    @PATCH("move")
    def move(
        self,
        dst_parent_id: str | None = None,
    ) -> Pep604NullableNode.MoveResult:
        Pep604NullableNode._calls.append(dst_parent_id)
        return {"dst_parent_id": dst_parent_id}


class OptionalNullableNode(BaseModel):
    __tablename__ = "optional_nullable_nodes"
    _calls: list[str | None] = []

    class MoveResult(TypedDict):
        dst_parent_id: str | None

    @PATCH("move")
    def move(
        self,
        dst_parent_id: Optional[str] = None,
    ) -> OptionalNullableNode.MoveResult:
        OptionalNullableNode._calls.append(dst_parent_id)
        return {"dst_parent_id": dst_parent_id}


class AuthoredNullableNode(Stack(BaseModel)):
    __tablename__ = "authored_nullable_nodes"
    _calls: list[str | None] = []

    class MoveResult(TypedDict):
        dst_parent_id: str | None

    @PATCH("move")
    def move(
        self,
        dst_parent_id: str | None = None,
    ) -> AuthoredNullableNode.MoveResult:
        AuthoredNullableNode._calls.append(dst_parent_id)
        return {"dst_parent_id": dst_parent_id}


PEP604_STACK = Stack(Pep604NullableNode)
OPTIONAL_STACK = Stack(OptionalNullableNode)


class FieldBackedNullableItem(Stack(BaseModel)):
    __tablename__ = "field_backed_nullable_request_items"

    status: Mapped[str]
    component: Mapped[str]

    @POST
    def create(self, status, component) -> dict[str, str]:
        row = FieldBackedNullableItem(status=status, component=component)
        Session.add(row)
        Session.commit()
        return {"id": row.id, "status": row.status, "component": row.component}

    @PATCH("{item_id}")
    def update(
        self,
        item_id: str,
        status: str | None = None,
        component: str | None = None,
    ) -> dict[str, str]:
        row = (
            Session.query(FieldBackedNullableItem)
            .filter(FieldBackedNullableItem.id == item_id)
            .one_or_none()
        )
        if row is None:
            return {
                "id": item_id,
                "status": status or "missing",
                "component": component or "missing",
            }
        if status is not None:
            row.status = status
        if component is not None:
            row.component = component
        Session.commit()
        return {"id": row.id, "status": row.status, "component": row.component}

    @GET("recent")
    def recent(
        self,
        component: str | None = None,
        status: str | None = None,
    ) -> list[dict[str, str]]:
        query = Session.query(FieldBackedNullableItem)
        if component is not None:
            query = query.filter(FieldBackedNullableItem.component == component)
        if status is not None:
            query = query.filter(FieldBackedNullableItem.status == status)
        return [
            {"id": row.id, "status": row.status, "component": row.component}
            for row in query.order_by(FieldBackedNullableItem.status).all()
        ]

    def recent_private(
        self,
        component: str | None = None,
        status: str | None = None,
    ) -> dict[str, str | None]:
        return {"component": component, "status": status}


@pytest.mark.parametrize(
    ("model", "stack"),
    [
        (Pep604NullableNode, PEP604_STACK),
        (OptionalNullableNode, OPTIONAL_STACK),
        (AuthoredNullableNode, AuthoredNullableNode),
    ],
)
def test_nullable_request_parameter_accepts_string_null_and_omission(
    model: type[BaseModel],
    stack,
) -> None:
    model._calls.clear()
    app = make_public_app(
        f"{model.__name__.lower()}-nullable-request",
        stacks=[stack],
        prefix="/api",
    )
    route = next(route for route in app.config.routes if route.method_name == "move")
    client = TestClient(app.app)

    string_response = client.patch(route.path, json={"dst_parent_id": "parent-1"})
    null_response = client.patch(route.path, json={"dst_parent_id": None})
    omitted_response = client.patch(route.path)

    assert string_response.status_code == 200
    assert string_response.json() == {"dst_parent_id": "parent-1"}
    assert null_response.status_code == 200
    assert null_response.json() == {"dst_parent_id": None}
    assert omitted_response.status_code == 200
    assert omitted_response.json() == {"dst_parent_id": None}
    assert model._calls == ["parent-1", None, None]


@pytest.mark.parametrize(
    ("model", "stack"),
    [
        (Pep604NullableNode, PEP604_STACK),
        (OptionalNullableNode, OPTIONAL_STACK),
        (AuthoredNullableNode, AuthoredNullableNode),
    ],
)
@pytest.mark.parametrize(
    "invalid_value",
    [
        1,
        True,
        ["parent-1"],
        {"unexpected": True},
    ],
)
def test_nullable_request_parameter_rejects_non_string_values(
    model: type[BaseModel],
    stack,
    invalid_value: object,
) -> None:
    model._calls.clear()
    app = make_public_app(
        f"{model.__name__.lower()}-nullable-invalid-request",
        stacks=[stack],
        prefix="/api",
    )
    route = next(route for route in app.config.routes if route.method_name == "move")

    response = TestClient(app.app).patch(
        route.path,
        json={"dst_parent_id": invalid_value},
    )

    assert response.status_code == 422
    assert response.json()["detail"]["details"]["errors"][0] == {
        "code": "string_type",
        "message": "Input should be a valid string",
        "field": "dst_parent_id",
    }
    assert model._calls == []


@pytest.mark.parametrize(
    "model",
    [
        Pep604NullableNode,
        OptionalNullableNode,
        AuthoredNullableNode,
    ],
)
def test_nullable_request_annotations_generate_the_same_client_contract(
    model: type[BaseModel],
    tmp_path: Path,
) -> None:
    openapi = _generate_openapi(StackFactory, [model], base_url="/api")
    operation = next(value["patch"] for value in openapi["paths"].values() if "patch" in value)
    property_schema = operation["requestBody"]["content"]["application/json"]["schema"][
        "properties"
    ]["dst_parent_id"]

    expected_schema = {
        "anyOf": [{"type": "string"}, {"type": "null"}],
        "default": None,
    }
    assert property_schema == expected_schema

    summary = generate_typescript(
        {
            "application": {
                "id": f"{model.__name__.lower()}-nullable-contract",
                "root": str(tmp_path),
            },
            "applications": {},
            "base_url": "/api",
        },
        openapi=openapi,
        router=None,
        model_catalog={},
        output_dir=tmp_path,
        options=ClientGenerationOptions(base_url="/api"),
    )
    artifacts = json.loads(Path(summary["artifacts"]).read_text(encoding="utf-8"))
    artifact_schema = artifacts["endpoints"][operation["operationId"]]["request_schema"][
        "properties"
    ]["dst_parent_id"]

    assert artifact_schema == expected_schema


def test_field_backed_patch_preserves_non_nullable_storage_contract() -> None:
    app = make_public_app(
        "field-backed-nullable-patch",
        stacks=[FieldBackedNullableItem],
        prefix="/api",
    )
    routes = {route.method_name: route for route in app.config.routes}

    with TestClient(app.app) as client:
        created = client.post(
            routes["create"].path,
            json={"status": "active", "component": "api"},
        ).json()
        update_path = routes["update"].path.replace("{item_id}", str(created["id"]))

        omitted = client.patch(update_path, json={})
        explicit_null = client.patch(update_path, json={"status": None})
        changed = client.patch(update_path, json={"status": "ready"})
        null_with_change = client.patch(
            update_path,
            json={"status": None, "component": "worker"},
        )
        invalid = client.patch(update_path, json={"status": 42})

    assert omitted.status_code == 200
    assert omitted.json()["status"] == "active"
    assert explicit_null.status_code == 200
    assert explicit_null.json()["status"] == "active"
    assert changed.status_code == 200
    assert changed.json()["status"] == "ready"
    assert null_with_change.status_code == 200
    assert null_with_change.json() == {
        "id": created["id"],
        "status": "ready",
        "component": "worker",
    }
    assert invalid.status_code == 422
    assert FieldBackedNullableItem.__table__.c.status.nullable is False
    assert FieldBackedNullableItem.__table__.c.component.nullable is False


def test_field_backed_query_and_private_filters_accept_none_fail_closed() -> None:
    app = make_public_app(
        "field-backed-nullable-filters",
        stacks=[FieldBackedNullableItem],
        prefix="/api",
    )
    routes = {route.method_name: route for route in app.config.routes}

    with TestClient(app.app) as client:
        for status, component in (("active", "api"), ("ready", "worker")):
            response = client.post(
                routes["create"].path,
                json={"status": status, "component": component},
            )
            assert response.status_code == 201

        assert len(client.get(routes["recent"].path).json()) == 2
        assert [
            item["status"]
            for item in client.get(
                routes["recent"].path,
                params={"component": "worker"},
            ).json()
        ] == ["ready"]
        assert [
            item["component"]
            for item in client.get(
                routes["recent"].path,
                params={"status": "active"},
            ).json()
        ] == ["api"]
        assert (
            len(
                client.get(
                    routes["recent"].path,
                    params={"status": "ready", "component": "worker"},
                ).json()
            )
            == 1
        )

        assert app._managed_execution.run_callable(
            FieldBackedNullableItem.recent,
            {"component": None, "status": None},
        )
        assert app._managed_execution.run_callable(
            FieldBackedNullableItem.recent_private,
            {},
        ) == {"component": None, "status": None}
        assert app._managed_execution.run_callable(
            FieldBackedNullableItem.recent_private,
            {"component": "api", "status": None},
        ) == {"component": "api", "status": None}
        with pytest.raises(ValidationError):
            app._managed_execution.run_callable(
                FieldBackedNullableItem.recent_private,
                {"component": ["api"]},
            )


def test_field_backed_nullable_contract_reaches_openapi_and_artifacts(
    tmp_path: Path,
) -> None:
    openapi = _generate_openapi(
        StackFactory,
        [FieldBackedNullableItem],
        base_url="/api",
    )
    patch_operation = next(
        value["patch"] for value in openapi["paths"].values() if "patch" in value
    )
    patch_schema = patch_operation["requestBody"]["content"]["application/json"]["schema"]
    nullable_schema = {
        "anyOf": [{"type": "string"}, {"type": "null"}],
        "default": None,
    }

    assert patch_schema["properties"]["status"] == nullable_schema
    assert patch_schema["properties"]["component"] == nullable_schema
    assert "status" not in patch_schema.get("required", [])
    assert "component" not in patch_schema.get("required", [])

    recent_operation = next(
        value["get"]
        for path, value in openapi["paths"].items()
        if path.endswith("/recent") and "get" in value
    )
    query_schemas = {
        parameter["name"]: parameter["schema"] for parameter in recent_operation["parameters"]
    }
    assert query_schemas == {
        "component": nullable_schema,
        "status": nullable_schema,
    }
    assert all(not parameter["required"] for parameter in recent_operation["parameters"])
    assert all("recent_private" not in path for path in openapi["paths"])

    summary = generate_typescript(
        {
            "application": {
                "id": "field-backed-nullable-contract",
                "root": str(tmp_path),
            },
            "applications": {},
            "base_url": "/api",
        },
        openapi=openapi,
        router=None,
        model_catalog={},
        output_dir=tmp_path,
        options=ClientGenerationOptions(base_url="/api"),
    )
    artifacts = json.loads(Path(summary["artifacts"]).read_text(encoding="utf-8"))
    endpoint = artifacts["endpoints"][patch_operation["operationId"]]

    assert endpoint["request_schema"]["properties"]["status"] == nullable_schema
    assert endpoint["request_schema"]["properties"]["component"] == nullable_schema
    assert all(
        "recent_private" not in str(candidate.get("id"))
        for candidate in artifacts["endpoints"].values()
    )
