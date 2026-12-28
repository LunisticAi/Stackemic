from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from stackemic import POST, STREAM, BaseModel, Session, Stack, Stackemic
from stackemic.core.errors import IdempotencyResponseUnavailable
from stackemic.plugins.idempotency import Idempotency
from stackemic.tooling.testing.helpers import LifespanTestClient, testing_database_for


def _app(surface: type, *, plugin: Idempotency | None = None, auth=None) -> Stackemic:
    return Stackemic(
        "idempotency-contract",
        stacks=[surface],
        plugins=[plugin or Idempotency()],
        database=testing_database_for([surface]),
        mode="dev",
        prefix="/api",
        policy_defaults={"auth": {"enabled": auth is not None}},
        auth_policy=auth,
    )


def test_sequential_duplicate_replays_durable_response_without_running_handler() -> None:
    calls: list[str] = []

    class Mutation(Stack(BaseModel)):
        __tablename__ = "idempotency_replay"

        @POST("", idempotency={"scope": "application"})
        def create(self, value: str) -> dict[str, Any]:
            calls.append(value)
            return {"value": value, "count": len(calls)}

    app = _app(Mutation)
    with LifespanTestClient(app.app) as client:
        first = client.post(
            "/api/idempotency_replay",
            json={"value": "one"},
            headers={"Idempotency-Key": "request-1"},
        )
        second = client.post(
            "/api/idempotency_replay",
            json={"value": "one"},
            headers={"Idempotency-Key": "request-1"},
        )

    assert first.status_code == 201
    assert second.status_code == first.status_code
    assert second.json() == first.json()
    assert second.headers.get("idempotency-replayed") == "true"
    assert calls == ["one"]


def test_same_key_with_different_payload_is_conflict() -> None:
    class Mutation(Stack(BaseModel)):
        __tablename__ = "idempotency_conflict"

        @POST("", idempotency={"scope": "application"})
        def create(self, value: str) -> dict[str, str]:
            return {"value": value}

    app = _app(Mutation)
    with LifespanTestClient(app.app) as client:
        first = client.post(
            "/api/idempotency_conflict",
            json={"value": "one"},
            headers={"Idempotency-Key": "request-1"},
        )
        conflict = client.post(
            "/api/idempotency_conflict",
            json={"value": "two"},
            headers={"Idempotency-Key": "request-1"},
        )

    assert first.status_code == 201
    assert conflict.status_code == 409
    assert conflict.json()["detail"]["code"] == "idempotency_key_conflict"


def test_auth_failure_does_not_reserve_key() -> None:
    allowed = False

    def auth(_route: Any, request: Any, _config: Any) -> None:
        if not allowed:
            from stackemic.core.errors import PermissionDeniedError

            raise PermissionDeniedError("denied")
        request.state.user = SimpleNamespace(is_active=True, is_superuser=False)

    class Mutation(Stack(BaseModel)):
        __tablename__ = "idempotency_auth"

        @POST("", idempotency={"scope": "application"})
        def create(self, value: str) -> dict[str, str]:
            return {"value": value}

    app = _app(Mutation, auth=auth)
    with LifespanTestClient(app.app) as client:
        denied = client.post(
            "/api/idempotency_auth", json={"value": "one"}, headers={"Idempotency-Key": "request-1"}
        )
        allowed = True
        accepted = client.post(
            "/api/idempotency_auth", json={"value": "one"}, headers={"Idempotency-Key": "request-1"}
        )

    assert denied.status_code == 403
    assert accepted.status_code == 201


def test_stream_idempotency_is_rejected_at_configuration_time() -> None:
    with pytest.raises(ValueError, match="stream.*idempotency|idempotency.*stream"):

        class InvalidSurface(Stack(BaseModel)):
            __tablename__ = "idempotency_stream"

            @STREAM
            @POST("", idempotency={"scope": "application"})
            def stream(self, value: str):
                yield value


def test_idempotency_plugin_exposes_bounded_response_configuration() -> None:
    plugin = Idempotency(max_response_bytes=1024)
    assert plugin.max_response_bytes == 1024

    with pytest.raises(ValueError, match="max_response_bytes"):
        Idempotency(max_response_bytes=0)
    for max_response_bytes in (1.0, float("inf")):
        with pytest.raises(ValueError, match="max_response_bytes"):
            Idempotency(max_response_bytes=max_response_bytes)

    for option in ("ttl_seconds", "lease_seconds"):
        with pytest.raises(ValueError, match=option):
            Idempotency(**{option: float("inf")})


@pytest.mark.parametrize("option", ["ttl_seconds", "lease_seconds"])
def test_invalid_route_duration_fails_closed(option: str) -> None:

    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from stackemic.core.contracts.config import RouteOptions, RouteSpec
    from stackemic.core.errors import IdempotencyBackendUnavailable
    from stackemic.core.execution.contracts import ExecutionRequest
    from stackemic.core.identity.ownership import EndpointOwnership
    from stackemic.plugins.idempotency import idempotency_schema_metadata

    engine = create_engine("sqlite:///:memory:")
    idempotency_schema_metadata().create_all(engine)
    plugin = Idempotency()
    plugin._app = SimpleNamespace(
        database_runtime=SimpleNamespace(session_local=sessionmaker(engine))
    )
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
        route_spec=route,
        payload={"value": "one"},
        headers={"Idempotency-Key": "request-1"},
    )

    with pytest.raises(IdempotencyBackendUnavailable, match=option):
        plugin.prepare(
            request,
            route,
            request.payload,
            EndpointOwnership("project", "root", "mutation"),
            {"enabled": True, "scope": "application", option: float("inf")},
        )


def test_concurrent_same_key_reports_in_progress_without_second_owner() -> None:
    """A second delivery cannot claim a live reservation."""

    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from stackemic.core.contracts.config import RouteOptions, RouteSpec
    from stackemic.core.execution.contracts import ExecutionRequest
    from stackemic.core.identity.ownership import EndpointOwnership
    from stackemic.plugins.idempotency import idempotency_schema_metadata

    engine = create_engine("sqlite:///:memory:")
    idempotency_schema_metadata().create_all(engine)
    plugin = Idempotency()
    plugin._app = SimpleNamespace(
        database_runtime=SimpleNamespace(session_local=sessionmaker(engine))
    )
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
        route_spec=route, payload={"value": "one"}, headers={"Idempotency-Key": "request-1"}
    )
    ownership = EndpointOwnership("project", "root", "mutation")
    first = plugin.prepare(
        request, route, request.payload, ownership, {"enabled": True, "scope": "application"}
    )

    with pytest.raises(Exception, match="in progress"):
        plugin.prepare(
            request, route, request.payload, ownership, {"enabled": True, "scope": "application"}
        )

    plugin.abort(first.token)


def test_completion_failure_rolls_back_business_transaction_and_retry_succeeds() -> None:
    calls: list[int] = []

    class FailingOnceIdempotency(Idempotency, name="idempotency", frozen=False):
        failed = False

        def complete(self, token, result, *, session=None) -> None:
            if not self.failed:
                self.failed = True
                raise IdempotencyResponseUnavailable(
                    "Forced idempotency completion persistence failure."
                )
            super().complete(token, result, session=session)

    class Mutation(Stack(BaseModel)):
        __tablename__ = "idempotency_atomic_mutations"

        id: int
        value: str

        @POST("", idempotency={"scope": "application"})
        def create(self, id: int, value: str) -> dict[str, Any]:
            calls.append(id)
            Session.add(Mutation(id=id, value=value))
            return {"id": id, "value": value}

    app = _app(Mutation, plugin=FailingOnceIdempotency())
    headers = {"Idempotency-Key": "atomic-1"}
    payload = {"id": 1, "value": "one"}

    with LifespanTestClient(app.app) as client:
        failed = client.post(
            "/api/idempotency_atomic_mutations",
            json=payload,
            headers=headers,
        )
        with app.database_runtime.session_local() as session:
            assert session.query(Mutation).count() == 0

        retried = client.post(
            "/api/idempotency_atomic_mutations",
            json=payload,
            headers=headers,
        )
        replayed = client.post(
            "/api/idempotency_atomic_mutations",
            json=payload,
            headers=headers,
        )

        with app.database_runtime.session_local() as session:
            assert session.query(Mutation).count() == 1

    assert failed.status_code == 500
    assert failed.json()["detail"]["code"] == "idempotency_response_unavailable"
    assert retried.status_code == 201
    assert replayed.status_code == 201
    assert replayed.json() == retried.json()
    assert replayed.headers["Idempotency-Replayed"] == "true"
    assert calls == [1, 1]


def _prepare_plugin():

    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from stackemic.core.contracts.config import RouteOptions, RouteSpec
    from stackemic.core.execution.contracts import ExecutionRequest
    from stackemic.plugins.idempotency import idempotency_schema_metadata

    engine = create_engine("sqlite:///:memory:")
    idempotency_schema_metadata().create_all(engine)
    plugin = Idempotency()
    plugin._app = SimpleNamespace(
        database_runtime=SimpleNamespace(session_local=sessionmaker(engine))
    )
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
        route_spec=route, payload={"value": "one"}, headers={"Idempotency-Key": "request-1"}
    )
    return plugin, route, request


def test_default_scope_separates_principals() -> None:
    from stackemic.core.identity.ownership import EndpointOwnership

    plugin, route, request = _prepare_plugin()
    alice = EndpointOwnership("project", "root", "mutation", principal_id="alice")
    bob = EndpointOwnership("project", "root", "mutation", principal_id="bob")

    first = plugin.prepare(request, route, request.payload, alice, {"enabled": True})
    second = plugin.prepare(request, route, request.payload, bob, {"enabled": True})

    assert first.replay is None
    assert second.replay is None
    plugin.abort(first.token)
    plugin.abort(second.token)


def test_default_scope_refuses_anonymous_callers() -> None:
    from stackemic.core.errors import IdempotencyKeyRequired
    from stackemic.core.identity.ownership import EndpointOwnership

    plugin, route, request = _prepare_plugin()
    anonymous = EndpointOwnership("project", "root", "mutation")

    with pytest.raises(IdempotencyKeyRequired) as refused:
        plugin.prepare(request, route, request.payload, anonymous, {"enabled": True})

    assert refused.value.code == "idempotency_identity_missing"


def test_application_scope_is_explicit() -> None:
    from stackemic.core.identity.ownership import EndpointOwnership

    plugin, route, request = _prepare_plugin()
    anonymous = EndpointOwnership("project", "root", "mutation")

    decision = plugin.prepare(
        request,
        route,
        request.payload,
        anonymous,
        {"enabled": True, "scope": "application"},
    )

    assert decision.replay is None
    plugin.abort(decision.token)
