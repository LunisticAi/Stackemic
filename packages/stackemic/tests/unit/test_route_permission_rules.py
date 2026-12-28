"""Every form that names a permission checks it, and no layer weakens the one above."""

from __future__ import annotations

from typing import Any

import pytest
from stackemic import DELETE, GET, WEBSOCKET, BaseModel, Stack, Stackemic
from stackemic.access import Access, AccessError
from stackemic.core.execution.policies.engine import tighten_policies
from stackemic.tooling.testing import testing_database_for
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

ACCESS = Access(permissions=("reports.read", "reports.publish", "host.use"))


class Caller:
    is_superuser = False

    def __init__(self, *granted: str) -> None:
        self.granted = granted


def _as(app: Stackemic, *granted: str) -> TestClient:
    """A client whose caller holds ``granted``."""

    async def identified(scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] != "lifespan":
            scope.setdefault("state", {})["user"] = Caller(*granted)
        await app.app(scope, receive, send)

    return TestClient(identified)


def _app(name: str, stacks: list[type], **options: Any) -> Stackemic:
    return Stackemic(
        name,
        stacks=stacks,
        database=testing_database_for(stacks),
        mode="dev",
        schema_management={"mode": "bootstrap"},
        **{"access": ACCESS, **options},
    )


class NamedReport(Stack(BaseModel)):
    __tablename__ = "named_reports"

    title: str = ""

    @GET("name", auth="reports.read")
    def by_name(self) -> str:
        return "ok"

    @GET("list", auth=["reports.read", "reports.publish"])
    def by_list(self) -> str:
        return "ok"

    @DELETE("delete", auth="reports.publish")
    def remove(self) -> str:
        return "ok"

    @WEBSOCKET("feed", auth="reports.read")
    async def feed(self, websocket: Any) -> None:
        await websocket.accept()
        await websocket.send_text("ok")
        await websocket.close()


def test_a_permission_name_in_auth_is_checked() -> None:
    app = _app("named", [NamedReport])
    with _as(app, "host.use") as client:
        assert client.get("/named_reports/name").status_code == 403
        assert client.get("/named_reports/list").status_code == 403
    with _as(app, "reports.read") as client:
        assert client.get("/named_reports/name").status_code == 200
        assert client.get("/named_reports/list").status_code == 200
        assert client.delete("/named_reports/delete").status_code == 403


def test_a_permission_name_in_websocket_auth_is_checked() -> None:
    app = _app("named_socket", [NamedReport])
    with _as(app, "host.use") as client, pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/named_reports/feed") as socket:
            socket.receive_text()
    with _as(app, "reports.read") as client:
        with client.websocket_connect("/named_reports/feed") as socket:
            assert socket.receive_text() == "ok"


@pytest.mark.parametrize("decorator", [GET, WEBSOCKET])
def test_an_undeclared_permission_name_in_auth_fails_at_construction(decorator: Any) -> None:
    class Unknown(Stack(BaseModel)):
        __tablename__ = "unknown_permission_reports"

        title: str = ""

        @decorator("secret", auth="reports.delete")
        async def secret(self, websocket: Any = None) -> str:
            return "ok"

    with pytest.raises(AccessError, match="'reports.delete'"):
        _app("unknown", [Unknown])


@pytest.mark.parametrize("auth", ["reports.read", {"permissions": ["reports.read"]}])
def test_permissions_named_twice_are_refused(auth: Any) -> None:
    with pytest.raises(ValueError, match="auth= or in permissions="):

        @GET("both", auth=auth, permissions=["reports.publish"])
        def both(self: Any) -> str:
            return "ok"


class OpenBase(BaseModel):
    __abstract__ = True
    __auth__ = {"required": False}


class ClosedModel(OpenBase):
    __tablename__ = "closed_model_reports"
    __policies__ = {"auth": True}

    title: str = ""

    @GET("peek")
    def peek(self) -> str:
        return "ok"


class OpenModel(OpenBase):
    __tablename__ = "open_model_reports"

    title: str = ""

    @GET("peek")
    def peek(self) -> str:
        return "ok"


class ClosedStack(Stack(OpenModel)):
    __policies__ = {"auth": True}

    @GET("own")
    def own(self) -> str:
        return "ok"


def test_the_policies_of_a_class_override_the_auth_of_its_base() -> None:
    app = _app("closed_model", [Stack(ClosedModel), Stack(OpenModel)])
    with TestClient(app.app) as client:
        assert client.get("/closed_model_reports/peek").status_code == 403
        assert client.get("/open_model_reports/peek").status_code == 200


def test_the_policies_of_a_stack_override_the_auth_of_its_model() -> None:
    with TestClient(_app("closed_stack", [ClosedStack]).app) as client:
        assert client.get("/open_model_reports/own").status_code == 403
        assert client.get("/open_model_reports/peek").status_code == 200


class HostPage(Stack(BaseModel)):
    __tablename__ = "host_pages"

    title: str = ""


class ChildReport(Stack(BaseModel)):
    __tablename__ = "child_reports"

    title: str = ""

    @GET("one", permissions=["reports.read"])
    def one(self) -> str:
        return "ok"

    @GET(
        "both",
        auth={
            "permissions": ["reports.read", "reports.publish"],
            "require_all_permissions": True,
        },
    )
    def both(self) -> str:
        return "ok"

    @GET("plain")
    def plain(self) -> str:
        return "ok"


@pytest.mark.parametrize(
    ("granted", "expected"),
    [
        ((), [403, 403, 403]),
        (("host.use",), [403, 403, 200]),
        (("reports.read",), [403, 403, 403]),
        (("host.use", "reports.read"), [200, 403, 200]),
        (("reports.read", "reports.publish"), [403, 403, 403]),
        (("host.use", "reports.read", "reports.publish"), [200, 200, 200]),
    ],
)
def test_a_merged_route_needs_its_own_permission_and_the_one_of_the_root(
    granted: tuple[str, ...], expected: list[int]
) -> None:
    child = _app("child", [ChildReport])
    root = _app(
        "root",
        [HostPage],
        apps=[child],
        apps_modes={"child": "merge"},
        policy_defaults={"auth": {"permissions": ["host.use"]}},
    )
    with _as(root, *granted) as client:
        paths = ("one", "both", "plain")
        assert [client.get(f"/child_reports/{path}").status_code for path in paths] == expected


def test_a_minimum_applies_once_however_often_it_is_added() -> None:
    route = {"auth": {"enabled": True, "permissions": ["reports.read"]}}
    root = {"auth": {"enabled": True, "permissions": ["host.use"]}}
    once = tighten_policies(route, root)
    assert tighten_policies(once, root) == once
    assert once["auth"]["permissions"] == ["reports.read"]
