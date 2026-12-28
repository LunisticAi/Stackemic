"""Integration tests for authored-route and normal error behavior."""

from __future__ import annotations

import pytest
from sqlalchemy import Integer, String
from sqlalchemy.orm import Mapped, mapped_column

try:
    from stackemic.tooling.testing.helpers import LifespanTestClient as TestClient

    STARLETTE_AVAILABLE = True
except ImportError:
    STARLETTE_AVAILABLE = False

from stackemic import GET, POST, BaseModel, Stack

from ._helpers import make_public_app


@pytest.mark.skipif(not STARLETTE_AVAILABLE, reason="Starlette not installed")
def test_synthetic_stream_route_is_absent_while_authored_route_remains() -> None:
    class Item(BaseModel):
        __tablename__ = "items_mode_errors"

        id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
        name: Mapped[str] = mapped_column(String(255))

        @GET("")
        def list(self):
            return []

    app = make_public_app(
        "mode-errors-authored-only",
        stacks=[Stack(Item)],
        prefix="/api",
    ).app
    client = TestClient(app)

    assert client.get("/api/items_mode_errors").status_code == 200
    assert client.get("/api/stream_items_mode_errors").status_code == 404


@pytest.mark.skipif(not STARLETTE_AVAILABLE, reason="Starlette not installed")
def test_invalid_authored_request_uses_normal_validation_error_mapping() -> None:
    class Item(BaseModel):
        __tablename__ = "validated_items_mode_errors"

        id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
        name: Mapped[str] = mapped_column(String(255))

        @POST("")
        def create(self, name):
            return {"name": name}

    app = make_public_app(
        "mode-errors-validation",
        stacks=[Stack(Item)],
        prefix="/api",
    ).app
    client = TestClient(app)

    response = client.post(
        "/api/validated_items_mode_errors",
        content="{not-json",
        headers={"content-type": "application/json"},
    )

    assert response.status_code == 422
    assert response.json()["detail"]["code"] in {
        "invalid_json",
        "validation_error",
        "validation_failed",
    }
