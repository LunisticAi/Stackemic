"""A merged child keeps its public routes unless the root author restricts them."""

from __future__ import annotations

from typing import Any

import pytest
from stackemic import GET, App, BaseModel, Stack, Stackemic
from stackemic.plugins.auth import Auth, AuthConfig
from stackemic.plugins.auth.providers.jwt import JWTConfig
from stackemic.plugins.sdk import PluginContribution
from stackemic.runtime.serve.startup_report import startup_facts
from stackemic.tooling.testing import testing_database_for
from starlette.testclient import TestClient

PUBLIC = {"auth": {"enabled": False, "required": False}}
CLOSED = {"auth": {"enabled": True, "required": True}}


class PublicRoot(Stack(BaseModel)):
    __tablename__ = "public_route_roots"

    name: str

    @GET("ping", auth=False)
    def ping(self) -> str:
        return "root"


class PublicChild(Stack(BaseModel)):
    __tablename__ = "public_route_children"

    name: str

    @GET("ping", auth=False)
    def ping(self) -> str:
        return "child"

    @GET("optional", auth={"required": False})
    def optional(self) -> str:
        return "optional"

    @GET("closed")
    def closed(self) -> str:
        return "closed"


class OpenClassChild(Stack(BaseModel)):
    __tablename__ = "public_class_children"
    __auth__ = {"enabled": False}

    name: str

    @GET("ping")
    def ping(self) -> str:
        return "class"


class PermissionDefaults:
    """A root plugin that closes the application on purpose."""

    name = "permission-defaults"

    def build(self, ctx: Any) -> PluginContribution:
        return PluginContribution(
            default_policies=((ctx.scope.id, {"auth": {"permissions": ["reports.read"]}}),)
        )


def _app(name: str, stacks: list[type], **options: Any) -> Stackemic:
    return Stackemic(
        name,
        stacks=stacks,
        database=testing_database_for([PublicRoot, PublicChild, OpenClassChild]),
        mode="dev",
        schema_management={"mode": "bootstrap"},
        **options,
    )


def _merged(child_options: dict[str, Any] | None = None, **root_options: Any) -> Stackemic:
    child = _app("child", [PublicChild, OpenClassChild], **(child_options or {}))
    return _app("root", [PublicRoot], apps=[child], **root_options)


def _status(app: Stackemic, *paths: str) -> list[int]:
    with TestClient(app.app) as client:
        return [client.get(path).status_code for path in paths]


def _notices(app: Stackemic) -> dict[str, str]:
    facts = startup_facts(app)
    assert facts is not None
    return {item["code"]: item["message"] for item in facts["notices"]}


CHILD = "/public_route_children"
MERGED = f"/apps/child{CHILD}"


def test_the_child_alone_serves_its_public_route() -> None:
    assert _status(_app("child", [PublicChild]), f"{CHILD}/ping", f"{CHILD}/closed") == [200, 403]


def test_a_preserved_child_serves_its_public_route() -> None:
    child = _app("child", [PublicChild])
    root = _app("root", [PublicRoot], apps=[App(child, mode="preserve")])

    assert _status(root, f"/apps/child{CHILD}/ping") == [200]


def test_a_merged_child_serves_its_public_routes() -> None:
    statuses = _status(
        _merged(),
        "/public_route_roots/ping",
        f"{MERGED}/ping",
        "/apps/child/public_class_children/ping",
        f"{MERGED}/optional",
        f"{MERGED}/closed",
    )

    assert statuses == [200, 200, 200, 200, 403]


@pytest.mark.parametrize(
    "root_options",
    [
        pytest.param({"policy_defaults": CLOSED}, id="policy-defaults"),
        pytest.param({"policy_defaults": {"auth": {"permissions": ["a.read"]}}}, id="permission"),
        pytest.param({"plugins": [PermissionDefaults()]}, id="plugin-permission"),
    ],
)
def test_an_explicit_root_restriction_closes_the_public_routes_of_the_child(
    root_options: dict[str, Any],
) -> None:
    statuses = _status(
        _merged(**root_options),
        "/public_route_roots/ping",
        f"{MERGED}/ping",
        "/apps/child/public_class_children/ping",
        f"{MERGED}/optional",
    )

    assert statuses == [200, 403, 403, 403]


def test_the_auth_plugin_alone_is_not_a_restriction() -> None:
    config = AuthConfig(jwt=JWTConfig(secret_key="s" * 32), user_model=PublicRoot)
    root = _merged(plugins=[Auth(config=config)])

    assert _status(root, f"{MERGED}/ping", f"{MERGED}/optional", f"{MERGED}/closed") == [
        200,
        200,
        403,
    ]


def test_child_defaults_do_not_open_routes_under_a_root_with_defaults() -> None:
    root = _merged({"policy_defaults": PUBLIC})

    assert _status(root, f"{MERGED}/ping", f"{MERGED}/closed") == [200, 403]


def test_child_defaults_open_routes_when_the_root_opens_its_own() -> None:
    root = _merged({"policy_defaults": PUBLIC}, policy_defaults=PUBLIC)

    assert _status(root, f"{MERGED}/closed") == [200]


def test_the_root_callback_sees_the_requirement_of_the_child_route() -> None:
    seen: dict[str, bool] = {}

    def policy(spec: Any, _request: Any, config: dict[str, Any]) -> None:
        seen[spec.method_name] = bool(config.get("required"))

    root = _merged(auth_policy=policy)
    assert _status(root, f"{MERGED}/ping", f"{MERGED}/optional", f"{MERGED}/closed") == [
        200,
        200,
        200,
    ]
    assert seen == {"optional": False, "closed": True}


def test_the_startup_report_names_the_routes_that_the_root_closes() -> None:
    root = _merged(policy_defaults=CLOSED)

    with TestClient(root.app):
        notices = _notices(root)

    assert "public_routes_closed_by_root" in notices
    message = notices["public_routes_closed_by_root"]
    assert message.startswith("2 routes of merged applications set auth=False")
    assert "policy_defaults" in message


def test_the_startup_report_has_no_such_notice_without_a_restriction() -> None:
    root = _merged()

    with TestClient(root.app):
        notices = _notices(root)

    assert "public_routes_closed_by_root" not in notices
