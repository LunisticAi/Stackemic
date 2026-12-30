"""Stack subclass routes read magic policies from the primary model and the stack class.

The policy source does not depend on ``__route__``: the merge order is application and plugin
defaults, then the primary model, then the stack class, then the route decorator.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import Boolean, Integer
from sqlalchemy.orm import Mapped, mapped_column
from stackemic import GET, BaseModel, Stack, Stackemic
from stackemic.access import Access
from stackemic.plugins.auth import Auth, AuthConfig
from stackemic.plugins.auth.providers import JWTConfig
from stackemic.runtime.serve.execution.managed import PrivateMethodRegistry
from stackemic.tooling.testing.helpers import testing_database_for
from starlette.testclient import TestClient

JWT = JWTConfig(secret_key="local-only-secret-local-only-secret-1234")


class PolicySourceUser(BaseModel):
    __tablename__ = "policy_source_users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    token_version: Mapped[int] = mapped_column(Integer, default=0)


class PolicySourceNote(BaseModel):
    __tablename__ = "policy_source_notes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)


class PolicySourceEntry(BaseModel):
    __tablename__ = "policy_source_entries"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)


class PolicySourceTag(BaseModel):
    __tablename__ = "policy_source_tags"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)


class PublicEvent(BaseModel):
    __tablename__ = "policy_source_public_events"
    __auth__ = {"required": False}

    id: Mapped[int] = mapped_column(Integer, primary_key=True)


class PublicTicket(BaseModel):
    __tablename__ = "policy_source_public_tickets"
    __auth__ = {"required": False}

    id: Mapped[int] = mapped_column(Integer, primary_key=True)


class PublicNotes(Stack(PolicySourceNote)):
    """No __route__: the path comes from the model, the policy from the stack."""

    __auth__ = {"required": False}

    def get(self) -> list[int]:
        return []

    @GET("private", auth=True)
    def private(self) -> dict[str, bool]:
        return {"ok": True}


class PublicJournal(Stack(PolicySourceEntry, PolicySourceTag)):
    """Two models and no __route__."""

    __auth__ = {"required": False}

    def get(self) -> list[int]:
        return []


class ClosedEvents(Stack(PublicEvent)):
    """A public model, closed by the stack, with a route name."""

    __route__ = "closed-events"
    __auth__ = True

    def get(self) -> list[int]:
        return []


class ClosedTickets(Stack(PublicTicket)):
    """A public model, closed by the stack, without a route name."""

    __auth__ = True

    def get(self) -> list[int]:
        return []


def _api(stacks: list[type] | None = None) -> Stackemic:
    stacks = stacks or [PublicNotes, PublicJournal]
    return Stackemic(
        "policy-source",
        stacks=stacks,
        prefix="/api",
        database=testing_database_for(stacks),
        plugins=[Auth(AuthConfig(jwt=JWT, user_model=PolicySourceUser))],
    )


def _route(stack: type, method_name: str) -> Any:
    return next(
        route
        for route in stack.get_config().routes
        if route.owner == stack.__name__ and route.method_name == method_name
    )


def test_stack_auth_opens_a_subclass_route_without_route_name_over_http() -> None:
    with TestClient(_api().app, raise_server_exceptions=False) as client:
        response = client.get("/api/policy_source_notes")

    assert response.status_code == 200
    assert response.json() == []


def test_stack_auth_opens_a_subclass_route_without_route_name_in_process() -> None:
    api = _api()
    with TestClient(api.app, raise_server_exceptions=False):
        assert api.stack(PublicNotes).get() == []


def test_stack_auth_opens_a_subclass_route_of_a_two_model_stack() -> None:
    api = _api()
    with TestClient(api.app, raise_server_exceptions=False) as client:
        response = client.get("/api/policy_source_entries")
        assert api.stack(PublicJournal).get() == []

    assert response.status_code == 200


def test_route_decorator_overrides_the_stack_auth() -> None:
    api = _api()
    with TestClient(api.app, raise_server_exceptions=False) as client:
        response = client.get("/api/policy_source_notes/private")
        assert api.stack(PublicNotes, principal=SimpleNamespace(id=1)).private() == {"ok": True}

    assert response.status_code == 403
    assert response.json()["detail"]["message"] == "Authentication required"


@pytest.mark.parametrize(
    ("stack", "path"),
    [(ClosedEvents, "/api/closed-events"), (ClosedTickets, "/api/policy_source_public_tickets")],
)
def test_stack_auth_true_closes_the_routes_of_a_public_model(stack: type, path: str) -> None:
    api = _api([stack])
    with TestClient(api.app, raise_server_exceptions=False) as client:
        response = client.get(path)
        assert api.stack(stack, principal=SimpleNamespace(id=1)).get() == []

    assert response.status_code == 403
    assert response.json()["detail"]["message"] == "Authentication required"


def test_stack_auth_true_closes_the_routes_of_a_public_application() -> None:
    class Closed(BaseModel):
        __tablename__ = "policy_source_closed"

        id: Mapped[int] = mapped_column(Integer, primary_key=True)

    class ClosedStack(Stack(Closed)):
        __auth__ = True

        def get(self) -> list[int]:
            return []

    api = Stackemic(
        "policy-source",
        stacks=[ClosedStack],
        prefix="/api",
        database=testing_database_for([ClosedStack]),
        policy_defaults={"auth": {"enabled": False, "required": False}},
    )
    with TestClient(api.app, raise_server_exceptions=False) as client:
        assert client.get("/api/policy_source_closed").status_code == 403


@pytest.mark.parametrize("stack_auth", [True, "health.read"])
@pytest.mark.parametrize("merged", [False, True])
def test_auth_false_opens_a_route_unless_the_root_application_closes_it(
    stack_auth: Any, merged: bool
) -> None:
    class ChildRecord(BaseModel):
        __tablename__ = "policy_source_child_records"

        id: Mapped[int] = mapped_column(Integer, primary_key=True)

    class RootRecord(BaseModel):
        __tablename__ = "policy_source_root_records"

        id: Mapped[int] = mapped_column(Integer, primary_key=True)

    class ChildStack(Stack(ChildRecord)):
        __auth__ = stack_auth

        @GET("health", auth=False)
        def health(self) -> dict[str, bool]:
            return {"ok": True}

        @GET("closed")
        def closed(self) -> dict[str, bool]:
            return {"ok": True}

    root_stack = Stack(RootRecord)

    def status(root_auth: dict[str, bool]) -> tuple[int, int]:
        child = Stackemic(
            "policy-source-child",
            stacks=[ChildStack],
            # A merged child takes the prefix of its root.
            **({} if merged else {"prefix": "/api"}),
            access=Access(permissions=("health.read",)),
            database=testing_database_for([ChildStack]),
            policy_defaults={"auth": {"required": False}},
        )
        api = child
        if merged:
            api = Stackemic(
                "policy-source-root",
                stacks=[root_stack],
                prefix="/api",
                access=Access(permissions=("health.read",)),
                apps=[child],
                database=testing_database_for([root_stack, ChildStack]),
                policy_defaults={"auth": root_auth},
            )
        with TestClient(api.app, raise_server_exceptions=False) as client:
            base = "/api/apps/policy-source-child" if merged else "/api"
            path = f"{base}/policy_source_child_records"
            return (
                client.get(f"{path}/health").status_code,
                client.get(f"{path}/closed").status_code,
            )

    assert status({"required": False}) == (200, 403)
    if merged:
        assert status({"required": True}) == (403, 403)


def test_subclass_route_merges_model_then_stack_policies_without_route_name() -> None:
    class Audited(BaseModel):
        __tablename__ = "policy_source_audited"
        __rate_limit__ = "7/min"
        __auth__ = {"required": True, "permissions": ["audited.read"]}

        id: Mapped[int] = mapped_column(Integer, primary_key=True)

    class AuditedStack(Stack(Audited)):
        __auth__ = {"required": False}

        def get(self) -> list[int]:
            return []

    policies = _route(AuditedStack, "get").options.policies

    assert policies["rate_limit"]["limit"] == "7/min"
    assert policies["auth"]["required"] is False
    assert policies["auth"]["permissions"] == ["audited.read"]


def test_subclass_route_keeps_model_policies_with_route_name() -> None:
    class Routed(BaseModel):
        __tablename__ = "policy_source_routed"
        __rate_limit__ = "9/min"

        id: Mapped[int] = mapped_column(Integer, primary_key=True)

    class RoutedStack(Stack(Routed)):
        __route__ = "routed"
        __auth__ = {"required": False}

        def get(self) -> list[int]:
            return []

    route = _route(RoutedStack, "get")

    assert route.path.endswith("/routed")
    assert route.options.policies["rate_limit"]["limit"] == "9/min"
    assert route.options.policies["auth"]["required"] is False


def test_stack_defaults_stay_below_model_and_stack_policies() -> None:
    class Limited(BaseModel):
        __tablename__ = "policy_source_limited"
        __rate_limit__ = "11/min"

        id: Mapped[int] = mapped_column(Integer, primary_key=True)

    class LimitedStack(Stack(Limited)):
        def get(self) -> list[int]:
            return []

    LimitedStack._stack_policy_defaults = {"rate_limit": {"enabled": True, "limit": "60/min"}}

    assert _route(LimitedStack, "get").options.policies["rate_limit"]["limit"] == "11/min"


def test_model_routes_do_not_read_the_stack_policies() -> None:
    class Owned(BaseModel):
        __tablename__ = "policy_source_owned"

        id: Mapped[int] = mapped_column(Integer, primary_key=True)

        @GET("own")
        def own(self) -> list[int]:
            return []

    class OwnedStack(Stack(Owned)):
        __rate_limit__ = "3/min"

    route = next(r for r in OwnedStack.get_config().routes if r.method_name == "own")

    assert route.owner == "Owned"
    assert "rate_limit" not in route.options.policies


def test_stack_private_methods_merge_model_then_stack_resilience() -> None:
    class Paced(BaseModel):
        __tablename__ = "policy_source_paced"
        __resilience__ = {"timeout_seconds": 3.0, "max_concurrency": 2}

        id: Mapped[int] = mapped_column(Integer, primary_key=True)

    class PacedStack(Stack(Paced)):
        __resilience__ = {"timeout_seconds": 1.5}

        def tick(self) -> None:
            return None

    spec = next(
        spec
        for spec in PrivateMethodRegistry([PacedStack], {}).all()
        if spec.owner_model is PacedStack and spec.method_name == "tick"
    )

    assert spec.resilience_policy["timeout_seconds"] == 1.5
    assert spec.resilience_policy["max_concurrency"] == 2
