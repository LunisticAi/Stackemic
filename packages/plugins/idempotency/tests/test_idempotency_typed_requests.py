"""Idempotent routes accept typed request parameters.

The executor gives request preflights a canonical JSON form of the validated
payload, so a route can take Pydantic models, lists of models, optional models,
datetimes and UUIDs and still replay or refuse a reused Idempotency-Key.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

import pydantic
import pytest
from stackemic import POST, BaseModel, SchemaManagementConfig, Stack, Stackemic
from stackemic.core.errors import ValidationError
from stackemic.databases import SQLite
from stackemic.plugins.idempotency import Idempotency
from stackemic.tooling.testing.helpers import LifespanTestClient


class Line(pydantic.BaseModel):
    sku: str
    quantity: int = 1


class Order(pydantic.BaseModel):
    reference: str
    lines: list[Line]


class Tagged(pydantic.BaseModel):
    name: str
    tags: set[str] = set()


_KEY_A = "12345678-1234-5678-1234-567812345678"
_KEY_B = "87654321-4321-8765-4321-876543218765"

# name, body, the same body with another value inside, and the handler's view of the value.
_CASES: list[tuple[str, dict[str, Any], dict[str, Any]]] = [
    ("model", {"line": {"sku": "a"}}, {"line": {"sku": "b"}}),
    ("models", {"lines": [{"sku": "a"}]}, {"lines": [{"sku": "a", "quantity": 2}]}),
    ("optional", {"line": {"sku": "a"}}, {"line": {"sku": "b"}}),
    ("optional", {}, {"line": {"sku": "a"}}),
    ("at", {"at": "2026-12-21T00:00:00Z"}, {"at": "2026-12-22T00:00:00Z"}),
    ("key", {"key": _KEY_A}, {"key": _KEY_B}),
    (
        "nested",
        {"order": {"reference": "r", "lines": [{"sku": "a"}]}},
        {"order": {"reference": "r", "lines": [{"sku": "b"}]}},
    ),
    ("tagged", {"item": {"name": "n", "tags": ["x", "y"]}}, {"item": {"name": "n"}}),
]


def _surface(calls: list[str]) -> type:
    def seen(name: str, value: Any) -> dict[str, Any]:
        calls.append(name)
        return {"route": name, "count": len(calls), "value": value}

    class Typed(Stack(BaseModel)):
        __tablename__ = "typed_requests"

        @POST("model", idempotency={"scope": "application"})
        def model(self, line: Line) -> dict[str, Any]:
            return seen("model", line.sku)

        @POST("models", idempotency={"scope": "application"})
        def models(self, lines: list[Line]) -> dict[str, Any]:
            return seen("models", [line.quantity for line in lines])

        @POST("optional", idempotency={"scope": "application"})
        def optional(self, line: Line | None = None) -> dict[str, Any]:
            return seen("optional", None if line is None else line.sku)

        @POST("at", idempotency={"scope": "application"})
        def at(self, at: datetime) -> dict[str, Any]:
            return seen("at", at.isoformat())

        @POST("key", idempotency={"scope": "application"})
        def key(self, key: uuid.UUID) -> dict[str, Any]:
            return seen("key", str(key))

        @POST("nested", idempotency={"scope": "application"})
        def nested(self, order: Order) -> dict[str, Any]:
            return seen("nested", order.lines[0].sku)

        @POST("tagged", idempotency={"scope": "application"})
        def tagged(self, item: Tagged) -> dict[str, Any]:
            return seen("tagged", sorted(item.tags))

        @POST("refusing", idempotency={"scope": "application"})
        def refusing(self, line: Line) -> dict[str, Any]:
            calls.append("refusing")
            if len(calls) == 1:
                raise ValidationError("Not yet.", code="not_yet")
            return {"route": "refusing", "value": line.sku}

    return Typed


def _app(tmp_path: Any, surface: type) -> Stackemic:
    return Stackemic(
        "idempotency-typed-requests",
        stacks=[surface],
        plugins=[Idempotency()],
        database=SQLite(str(tmp_path / "typed-requests.db")),
        mode="dev",
        prefix="/api",
        project_root=tmp_path,
        schema_management=SchemaManagementConfig(mode="bootstrap"),
        policy_defaults={"auth": {"enabled": False, "required": False}},
    )


@pytest.mark.parametrize(
    ("route", "body", "other"),
    _CASES,
    ids=[f"{case[0]}-{index}" for index, case in enumerate(_CASES)],
)
def test_typed_parameter_replays_and_refuses_a_changed_value(
    tmp_path: Any, route: str, body: dict[str, Any], other: dict[str, Any]
) -> None:
    calls: list[str] = []
    path = f"/api/typed_requests/{route}"
    headers = {"Idempotency-Key": f"{route}-key"}

    with LifespanTestClient(_app(tmp_path, _surface(calls)).app) as client:
        first = client.post(path, json=body, headers=headers)
        replay = client.post(path, json=body, headers=headers)
        conflict = client.post(path, json=other, headers=headers)

    assert first.status_code == 201, first.text
    assert replay.status_code == 201, replay.text
    assert replay.json() == first.json()
    assert replay.headers.get("idempotency-replayed") == "true"
    assert conflict.status_code == 409, conflict.text
    assert conflict.json()["detail"]["code"] == "idempotency_key_conflict"
    assert calls == [route]


def test_omitted_default_and_sent_default_share_one_fingerprint(tmp_path: Any) -> None:
    calls: list[str] = []
    headers = {"Idempotency-Key": "default-key"}

    with LifespanTestClient(_app(tmp_path, _surface(calls)).app) as client:
        first = client.post(
            "/api/typed_requests/model", json={"line": {"sku": "a"}}, headers=headers
        )
        replay = client.post(
            "/api/typed_requests/model",
            json={"line": {"sku": "a", "quantity": 1}},
            headers=headers,
        )

    assert first.status_code == 201, first.text
    assert replay.status_code == 201, replay.text
    assert replay.headers.get("idempotency-replayed") == "true"
    assert calls == ["model"]


def test_set_order_does_not_change_the_fingerprint(tmp_path: Any) -> None:
    calls: list[str] = []
    headers = {"Idempotency-Key": "set-key"}
    path = "/api/typed_requests/tagged"

    with LifespanTestClient(_app(tmp_path, _surface(calls)).app) as client:
        first = client.post(
            path, json={"item": {"name": "n", "tags": ["x", "y", "z"]}}, headers=headers
        )
        replay = client.post(
            path, json={"item": {"name": "n", "tags": ["z", "y", "x"]}}, headers=headers
        )

    assert first.status_code == 201, first.text
    assert replay.status_code == 201, replay.text
    assert replay.headers.get("idempotency-replayed") == "true"
    assert calls == ["tagged"]


def test_key_refused_by_the_handler_is_released_for_a_retry(tmp_path: Any) -> None:
    calls: list[str] = []
    headers = {"Idempotency-Key": "refused-key"}
    body = {"line": {"sku": "a"}}

    with LifespanTestClient(_app(tmp_path, _surface(calls)).app) as client:
        refused = client.post("/api/typed_requests/refusing", json=body, headers=headers)
        retried = client.post("/api/typed_requests/refusing", json=body, headers=headers)
        replay = client.post("/api/typed_requests/refusing", json=body, headers=headers)

    assert refused.status_code == 422, refused.text
    assert refused.json()["detail"]["code"] == "not_yet"
    assert retried.status_code == 201, retried.text
    assert replay.status_code == 201, replay.text
    assert replay.headers.get("idempotency-replayed") == "true"
    assert calls == ["refusing", "refusing"]
