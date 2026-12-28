"""A merged child owns its routes, whatever prefix the root or the child sets."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from stackemic import GET, Artefact, BaseModel, Factory, Stack, Stackemic
from stackemic.core.execution.policies.contracts import PolicyPlugin
from stackemic.databases import SQLite
from stackemic.errors import PermissionDeniedError
from stackemic.plugins.sdk import PluginContribution
from stackemic.tooling.testing import testing_database_for
from starlette.testclient import TestClient

pytestmark = pytest.mark.filterwarnings("ignore:Merged application .* sets prefix:UserWarning")

any_prefix_layout = pytest.mark.parametrize(
    ("root_prefix", "child_prefix"),
    [
        ("", ""),
        ("/api", "/api"),
        ("/api", ""),
        ("", "/child-api"),
        ("/api", "/child-api"),
    ],
)
any_root_prefix = pytest.mark.parametrize("root_prefix", ["", "/api"])
ENFORCED_AUTH = {"auth": {"enabled": True, "required": False}}
# Composition deep-copies plugins, so a sink held by the plugin would hide calls from its clone.
WRAPPED_PATHS: list[str] = []


@pytest.fixture(autouse=True)
def _forget_wrapped_paths() -> None:
    WRAPPED_PATHS.clear()


class OwnedRoot(Stack(BaseModel)):
    __tablename__ = "owned_root_surfaces"

    name: str

    @GET("hello")
    def hello(self) -> str:
        return "root"


class OwnedChild(Stack(BaseModel)):
    __tablename__ = "owned_child_surfaces"

    name: str

    @GET("secret")
    def secret(self) -> str:
        return "handler-ran"

    @GET("context")
    def context(self) -> str:
        return self.ctx.component


class OwnedSibling(Stack(BaseModel)):
    __tablename__ = "owned_sibling_surfaces"

    name: str

    @GET("sibling")
    def sibling(self) -> str:
        return "sibling"


class OwnedItem(BaseModel):
    __tablename__ = "owned_items"

    name: str

    @GET("listed")
    def listed(self) -> str:
        return "listed"


class ListedStack(Stack(OwnedItem)):
    pass


class ExtendedStack(ListedStack):
    @GET("extended")
    def extended(self) -> str:
        return "extended"


class OwnedFactory(Factory):
    tag = "owned"

    def load(self) -> SimpleNamespace:
        return SimpleNamespace(teams=[SimpleNamespace(name="Owned", slug="owned_factory")])

    for team in data.teams:  # noqa: F821

        class TeamRun(Artefact(BaseModel)):
            __name__ = f"{team.name}Run"  # noqa: F821
            __tablename__ = f"{team.slug}_runs"  # noqa: F821
            run_id: str

            @GET("status")
            def status(self) -> str:
                return "ok"


class ChildHeaderMiddleware:
    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        async def send_with_header(message: Any) -> None:
            if message["type"] == "http.response.start":
                headers = [*message.get("headers", ()), (b"x-child-middleware", b"ran")]
                message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, send_with_header)


class ChildPlugin:
    name = "owned-child-plugin"

    def build(self, _ctx: Any) -> PluginContribution:
        def wrapper(handler: Any, context: Any) -> Any:
            async def wrapped(request: Any) -> Any:
                WRAPPED_PATHS.append(context.route_path)
                return await handler(request)

            return wrapped

        return PluginContribution(
            handler_wrappers=(wrapper,),
            middlewares=((ChildHeaderMiddleware, {}),),
        )


class RootGuardPolicy(PolicyPlugin):
    name = "root-guard"

    def before(self, _context: Any, _config: dict[str, Any]) -> None:
        raise PermissionDeniedError("root guard refuses")


class RootGuard:
    name = "root-guard"

    def build(self, _ctx: Any) -> PluginContribution:
        return PluginContribution(policy_plugins=(RootGuardPolicy(),))


def _runtime(
    name: str,
    *,
    stacks: list[type],
    database: Any = None,
    **kwargs: Any,
) -> Stackemic:
    kwargs.setdefault("policy_defaults", {"auth": {"enabled": False}})
    return Stackemic(
        name,
        stacks=stacks,
        database=database or testing_database_for(stacks),
        mode="dev",
        schema_management={"mode": "bootstrap"},
        **kwargs,
    )


def _merged_root(*children: Stackemic, stacks: list[type], **kwargs: Any) -> Stackemic:
    return _runtime(
        "root",
        stacks=[OwnedRoot],
        database=testing_database_for([OwnedRoot, *stacks]),
        apps=list(children),
        apps_modes={child.project_key: "merge" for child in children},
        **kwargs,
    )


def _compose(
    root_prefix: str,
    child_prefix: str,
    *,
    child: dict[str, Any] | None = None,
    root: dict[str, Any] | None = None,
) -> tuple[Stackemic, Stackemic]:
    merged = _runtime("child", stacks=[OwnedChild], prefix=child_prefix, **(child or {}))
    return _merged_root(merged, stacks=[OwnedChild], prefix=root_prefix, **(root or {})), merged


def _owners(app: Stackemic) -> dict[str, str | None]:
    return {route.method_name: route.application_id for route in app.config.iter_routes()}


def _path(app: Stackemic, method_name: str) -> str:
    return next(
        route.path for route in app.config.iter_routes() if route.method_name == method_name
    )


@any_prefix_layout
def test_every_merged_route_names_its_application(root_prefix: str, child_prefix: str) -> None:
    root, child = _compose(root_prefix, child_prefix)

    assert _owners(root) == {"hello": None, "secret": "child", "context": "child"}
    assert _path(root, "secret").startswith(f"{root_prefix}/")
    assert set(_owners(child).values()) == {None}


@any_prefix_layout
def test_the_child_policy_refuses_its_routes(root_prefix: str, child_prefix: str) -> None:
    calls: list[str] = []

    def refuse(spec: Any, _request: Any, _config: Any) -> None:
        calls.append(spec.path)
        raise PermissionDeniedError("child refuses")

    root, _ = _compose(
        root_prefix,
        child_prefix,
        child={"auth_policy": refuse, "policy_defaults": ENFORCED_AUTH},
    )

    with TestClient(root.app) as client:
        refused = client.get(_path(root, "secret"))
        root_route = client.get(_path(root, "hello"))

    assert refused.status_code == 403
    assert "child refuses" in refused.text
    assert "handler-ran" not in refused.text
    assert calls == [_path(root, "secret")]
    assert root_route.status_code == 200


@any_prefix_layout
def test_the_child_keeps_its_context_wrappers_and_middleware(
    root_prefix: str,
    child_prefix: str,
) -> None:
    root, _ = _compose(
        root_prefix,
        child_prefix,
        child={"ctx": {"component": "child"}, "plugins": [ChildPlugin()]},
    )

    with TestClient(root.app) as client:
        child_response = client.get(_path(root, "context"))
        root_response = client.get(_path(root, "hello"))

    assert child_response.json() == "child"
    assert "x-child-middleware" in child_response.headers
    assert root_response.json() == "root"
    assert "x-child-middleware" not in root_response.headers
    assert WRAPPED_PATHS == [_path(root, "context")]


@any_prefix_layout
def test_a_root_policy_tells_merged_routes_from_root_routes(
    root_prefix: str,
    child_prefix: str,
) -> None:
    def refuse_child_routes(spec: Any, _request: Any, _config: Any) -> None:
        if spec.application_id == "child":
            raise PermissionDeniedError("not served here")

    root, _ = _compose(
        root_prefix,
        child_prefix,
        root={"auth_policy": refuse_child_routes, "policy_defaults": ENFORCED_AUTH},
    )

    with TestClient(root.app) as client:
        refused = client.get(_path(root, "secret"))
        allowed = client.get(_path(root, "hello"))

    assert refused.status_code == 403
    assert "not served here" in refused.text
    assert allowed.json() == "root"


@any_prefix_layout
def test_a_root_policy_plugin_stays_on_root_routes(root_prefix: str, child_prefix: str) -> None:
    root, _ = _compose(
        root_prefix,
        child_prefix,
        root={
            "plugins": [RootGuard()],
            "policy_defaults": {"auth": {"enabled": False}, "root-guard": {"enabled": True}},
        },
    )

    with TestClient(root.app) as client:
        root_route = client.get(_path(root, "hello"))
        child_route = client.get(_path(root, "secret"))

    assert root_route.status_code == 403
    assert child_route.json() == "handler-ran"


@any_root_prefix
def test_each_merged_child_owns_only_its_own_routes(root_prefix: str) -> None:
    child = _runtime("child", stacks=[OwnedChild])
    sibling = _runtime("sibling", stacks=[OwnedSibling])

    root = _merged_root(child, sibling, stacks=[OwnedChild, OwnedSibling], prefix=root_prefix)

    assert _owners(root) == {
        "hello": None,
        "secret": "child",
        "context": "child",
        "sibling": "sibling",
    }


@any_root_prefix
def test_a_subclassed_merged_stack_stays_with_its_application(root_prefix: str) -> None:
    assert ListedStack._stack_scope_id != ExtendedStack._stack_scope_id
    child = _runtime("child", stacks=[ListedStack])

    root = _merged_root(child, stacks=[ListedStack], prefix=root_prefix)

    assert _owners(root) == {"hello": None, "listed": "child", "extended": "child"}


@any_root_prefix
def test_a_merged_factory_product_stays_with_its_application(root_prefix: str) -> None:
    child = _runtime("child", stacks=[], factories=[OwnedFactory], database=SQLite())

    root = _merged_root(child, stacks=[], prefix=root_prefix)

    assert _owners(root) == {"hello": None, "status": "child"}


@any_root_prefix
def test_the_graph_hash_records_who_owns_a_merged_route(root_prefix: str) -> None:
    def hash_without_owners(app: Stackemic) -> str:
        graph = app.config.clone()
        for route in graph.iter_routes():
            route.application_id = None
        graph.refresh_hash()
        return graph.hash

    first = _merged_root(
        _runtime("child", stacks=[OwnedChild]),
        stacks=[OwnedChild],
        prefix=root_prefix,
    )
    second = _merged_root(
        _runtime("other", stacks=[OwnedChild]),
        stacks=[OwnedChild],
        prefix=root_prefix,
    )

    assert first.config.hash != second.config.hash
    assert hash_without_owners(first) == hash_without_owners(second)
