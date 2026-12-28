from __future__ import annotations

import pytest
from stackemic import POST, BaseModel, Stack, Stackemic
from stackemic.tooling.testing.helpers import LifespanTestClient as TestClient
from stackemic.tooling.testing.helpers import testing_database_for


def _iter_chunks(*chunks: bytes):
    for chunk in chunks:
        yield chunk


@pytest.mark.integration
def test_default_global_body_limit_rejects_payload_over_one_megabyte() -> None:
    class Item(BaseModel):
        __tablename__ = "body_size_default_limit"
        id: int

        @POST
        def create(self, payload):
            return {"size": len(payload)}

    app = Stackemic(
        "body-size-default-limit",
        stacks=[Stack(Item)],
        database=testing_database_for([Stack(Item)]),
        policy_defaults={"auth": {"enabled": False}},
    )
    client = TestClient(app.app)

    response = client.post(
        "/body_size_default_limit/create",
        json={"payload": "x" * (1024 * 1024 + 32)},
    )
    assert response.status_code == 413
    assert response.json().get("detail", {}).get("code") == "payload_too_large"


@pytest.mark.integration
def test_global_body_limit_can_be_raised() -> None:
    class Item(BaseModel):
        __tablename__ = "body_size_global_limit"
        id: int

        @POST
        def create(self, payload):
            return {"size": len(payload)}

    app = Stackemic(
        "body-size-global-limit",
        stacks=[Stack(Item)],
        database=testing_database_for([Stack(Item)]),
        policy_defaults={"auth": {"enabled": False}},
        max_body_bytes=4 * 1024 * 1024,
    )
    client = TestClient(app.app)

    response = client.post(
        "/body_size_global_limit/create",
        json={"payload": "x" * (2 * 1024 * 1024)},
    )
    assert response.status_code == 201
    assert response.json()["size"] == 2 * 1024 * 1024


@pytest.mark.integration
def test_route_override_can_exceed_global_limit_and_chunked_payload_uses_override() -> None:
    class Item(BaseModel):
        __tablename__ = "body_size_route_override"
        id: int

        @POST("global")
        def create_global(self, payload):
            return {"size": len(payload)}

        @POST("override", max_body_bytes=2 * 1024 * 1024)
        def create_override(self, payload):
            return {"size": len(payload)}

    app = Stackemic(
        "body-size-route-override",
        stacks=[Stack(Item)],
        database=testing_database_for([Stack(Item)]),
        policy_defaults={"auth": {"enabled": False}},
        max_body_bytes=1 * 1024 * 1024,
    )
    client = TestClient(app.app)

    oversized = "x" * (int(1.5 * 1024 * 1024))

    rejected = client.post(
        "/body_size_route_override/global",
        json={"payload": oversized},
    )
    assert rejected.status_code == 413
    assert rejected.json().get("detail", {}).get("code") == "payload_too_large"

    accepted = client.post(
        "/body_size_route_override/override",
        json={"payload": oversized},
    )
    assert accepted.status_code == 201
    assert accepted.json()["size"] == int(1.5 * 1024 * 1024)

    chunked = client.request(
        "POST",
        "/body_size_route_override/override",
        content=_iter_chunks(b'{"payload":"', oversized.encode("utf-8"), b'"}'),
        headers={
            "content-type": "application/json",
            "transfer-encoding": "chunked",
        },
    )
    assert chunked.status_code == 201
    assert chunked.json()["size"] == int(1.5 * 1024 * 1024)
