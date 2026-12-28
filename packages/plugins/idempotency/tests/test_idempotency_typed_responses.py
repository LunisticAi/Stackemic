"""Idempotency stores the JSON body that the HTTP response encoder sends.

Endpoints return typed values (Pydantic models, lists of models, datetimes).
Completion encodes them the same way as the response, so the replay returns the
same JSON. A route that declares idempotency owns its single commit, so a
result that cannot be stored rolls the mutation back and releases the key.
"""

from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from typing import Any

import pydantic
import pytest
from stackemic import POST, BaseModel, SchemaManagementConfig, Session, Stack, Stackemic
from stackemic.databases import SQLite
from stackemic.plugins.idempotency import Idempotency
from stackemic.tooling.testing.helpers import LifespanTestClient


class ChargeView(pydantic.BaseModel):
    id: int
    amount: int


class StampedView(pydantic.BaseModel):
    id: int
    created_at: datetime


_CREATED_AT = datetime(2026, 10, 16, 9, 30, tzinfo=timezone.utc)


def _app(tmp_path: Any, *stacks: type, plugin: Idempotency | None = None) -> Stackemic:
    app = Stackemic(
        "idempotency-typed",
        stacks=list(stacks),
        plugins=[plugin or Idempotency()],
        database=SQLite(str(tmp_path / "typed.db")),
        mode="dev",
        prefix="/api",
        project_root=tmp_path,
        schema_management=SchemaManagementConfig(mode="bootstrap"),
        policy_defaults={"auth": {"enabled": False, "required": False}},
    )
    return app


def _post_twice(client: LifespanTestClient, path: str, payload: dict[str, Any], key: str):
    headers = {"Idempotency-Key": key}
    first = client.post(path, json=payload, headers=headers)
    replay = client.post(path, json=payload, headers=headers)
    return first, replay


def _rows(tmp_path: Any, table: str) -> int:
    with closing(sqlite3.connect(tmp_path / "typed.db")) as connection, connection:
        return int(connection.execute(f"SELECT count(*) FROM {table}").fetchone()[0])


def _key_states(tmp_path: Any) -> list[str]:
    with closing(sqlite3.connect(tmp_path / "typed.db")) as connection, connection:
        rows = connection.execute("SELECT state FROM stackemic_request_idempotency").fetchall()
    return [str(row[0]) for row in rows]


def test_typed_model_and_dict_returns_both_complete_and_replay(tmp_path) -> None:
    calls: list[str] = []

    class Charge(Stack(BaseModel)):
        __tablename__ = "typed_charges"

        amount: int

        @POST("typed", idempotency={"scope": "application"})
        def create_typed(self, amount: int) -> ChargeView:
            calls.append("typed")
            return ChargeView(id=len(calls), amount=amount)

        @POST("plain", idempotency={"scope": "application"})
        def create_plain(self, amount: int) -> dict[str, int]:
            calls.append("plain")
            return {"id": len(calls), "amount": amount}

    with LifespanTestClient(_app(tmp_path, Charge).app) as client:
        typed, typed_replay = _post_twice(client, "/api/typed_charges/typed", {"amount": 5}, "t")
        plain, plain_replay = _post_twice(client, "/api/typed_charges/plain", {"amount": 5}, "p")

    assert typed.status_code == 201, typed.text
    assert typed.json() == {"id": 1, "amount": 5}
    assert typed_replay.status_code == 201
    assert typed_replay.json() == typed.json()
    assert typed_replay.headers.get("idempotency-replayed") == "true"
    assert plain.status_code == 201, plain.text
    assert plain_replay.json() == plain.json()
    assert plain_replay.headers.get("idempotency-replayed") == "true"
    assert calls == ["typed", "plain"]


def test_list_of_models_and_datetime_field_replay_the_encoded_json(tmp_path) -> None:
    calls: list[str] = []

    class Batch(Stack(BaseModel)):
        __tablename__ = "typed_batches"

        amount: int

        @POST("many", idempotency={"scope": "application"})
        def create_many(self, amount: int) -> list[ChargeView]:
            calls.append("many")
            return [ChargeView(id=1, amount=amount), ChargeView(id=2, amount=amount * 2)]

        @POST("stamped", idempotency={"scope": "application"})
        def create_stamped(self, amount: int) -> StampedView:
            calls.append("stamped")
            return StampedView(id=amount, created_at=_CREATED_AT)

    with LifespanTestClient(_app(tmp_path, Batch).app) as client:
        many, many_replay = _post_twice(client, "/api/typed_batches/many", {"amount": 3}, "m")
        stamped, stamped_replay = _post_twice(
            client, "/api/typed_batches/stamped", {"amount": 4}, "s"
        )

    assert many.status_code == 201, many.text
    assert many.json() == [{"id": 1, "amount": 3}, {"id": 2, "amount": 6}]
    assert many_replay.json() == many.json()
    assert many_replay.headers.get("idempotency-replayed") == "true"
    assert stamped.status_code == 201, stamped.text
    assert stamped.json() == {"id": 4, "created_at": "2026-10-16T09:30:00Z"}
    assert stamped_replay.json() == stamped.json()
    assert stamped_replay.headers.get("idempotency-replayed") == "true"
    assert calls == ["many", "stamped"]


def _reserve(plugin: Idempotency, key: str, config: dict[str, Any] | None = None):
    from stackemic.core.contracts.config import RouteOptions, RouteSpec
    from stackemic.core.execution.contracts import ExecutionRequest
    from stackemic.core.identity.ownership import EndpointOwnership

    route = RouteSpec(
        id="mutation",
        owner="Mutation",
        path="/mutation",
        http_method="POST",
        method_name="create",
        handler=lambda self, value: value,
        options=RouteOptions(policies={"idempotency": {"enabled": True}}),
    )
    request = ExecutionRequest(
        route_spec=route, payload={"value": "one"}, headers={"Idempotency-Key": key}
    )
    return plugin.prepare(
        request,
        route,
        request.payload,
        EndpointOwnership("project", "root", "mutation"),
        {"enabled": True, "scope": "application", **(config or {})},
    )


def _standalone_plugin(tmp_path: Any, **options: Any) -> Idempotency:
    from types import SimpleNamespace

    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from stackemic.plugins.idempotency import idempotency_schema_metadata

    engine = create_engine(f"sqlite:///{tmp_path / 'typed.db'}")
    idempotency_schema_metadata().create_all(engine)
    plugin = Idempotency(**options)
    plugin._app = SimpleNamespace(
        database_runtime=SimpleNamespace(session_local=sessionmaker(engine))
    )
    return plugin


def test_unstorable_result_without_handler_commit_keeps_the_key_releasable(tmp_path) -> None:
    """A cache hit or a replay ran no handler, so the key is released, not failed."""
    from stackemic.core.errors import IdempotencyResponseUnavailable
    from stackemic.core.execution.contracts import ExecutionResult

    plugin = _standalone_plugin(tmp_path, max_response_bytes=64)
    token = _reserve(plugin, "cached").token

    with pytest.raises(IdempotencyResponseUnavailable, match="size limit"):
        plugin.complete(token, ExecutionResult(status=200, data={"blob": "x" * 128}))
    assert _key_states(tmp_path) == ["running"]

    plugin.abort(token)
    assert _key_states(tmp_path) == []
    assert _reserve(plugin, "cached").token is not None


@pytest.mark.parametrize(
    ("bad_result", "code", "good_result"),
    [
        ({"ratio": float("nan")}, "idempotency_response_unavailable", {"ratio": 1.0}),
        ({"blob": "x" * 2048}, "idempotency_response_too_large", {"blob": "ok"}),
    ],
    ids=["unencodable", "too-large"],
)
def test_unstorable_result_rolls_back_a_managed_mutation_and_releases_the_key(
    tmp_path, bad_result, code, good_result
) -> None:
    calls: list[int] = []

    class Meter(Stack(BaseModel)):
        __tablename__ = "typed_meters"

        amount: int

        @POST("", idempotency={"scope": "application"})
        def create(self, amount: int) -> dict[str, Any]:
            calls.append(amount)
            Session.add(Meter(amount=amount))
            result = bad_result if len(calls) == 1 else good_result
            return {"amount": amount, **result}

    app = _app(tmp_path, Meter, plugin=Idempotency(max_response_bytes=1024))
    with LifespanTestClient(app.app, raise_server_exceptions=False) as client:
        headers = {"Idempotency-Key": "managed"}
        failed = client.post("/api/typed_meters", json={"amount": 2}, headers=headers)
        rows_after_failure = _rows(tmp_path, "typed_meters")
        retried = client.post("/api/typed_meters", json={"amount": 2}, headers=headers)

    assert failed.status_code == 500
    assert failed.json()["detail"]["code"] == code
    assert rows_after_failure == 0
    assert retried.status_code == 201, retried.text
    assert calls == [2, 2]
    assert _rows(tmp_path, "typed_meters") == 1


def test_explicit_commit_in_an_idempotent_route_is_refused(tmp_path) -> None:
    calls: list[int] = []

    class Payment(Stack(BaseModel)):
        __tablename__ = "typed_payments"

        amount: int

        @POST("", idempotency={"scope": "application"})
        def create(self, amount: int) -> dict[str, Any]:
            calls.append(amount)
            Session.add(Payment(amount=amount))
            Session.commit()
            return {"amount": amount}

    with LifespanTestClient(_app(tmp_path, Payment).app, raise_server_exceptions=False) as client:
        headers = {"Idempotency-Key": "refused"}
        first = client.post("/api/typed_payments", json={"amount": 3}, headers=headers)
        rows_after_first = _rows(tmp_path, "typed_payments")
        second = client.post("/api/typed_payments", json={"amount": 3}, headers=headers)

    assert first.status_code == 500
    assert first.json()["detail"]["code"] == "explicit_commit_refused"
    assert rows_after_first == 0
    assert second.status_code == 500
    assert second.json()["detail"]["code"] == "explicit_commit_refused"
    assert calls == [3, 3]
    assert _rows(tmp_path, "typed_payments") == 0
