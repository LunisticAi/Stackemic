"""Focused selector coverage for the shared endpoint membership resolver."""

from __future__ import annotations

from dataclasses import replace
from types import MappingProxyType, SimpleNamespace

import pytest
from stackemic.adapters.sdk.declarations import (
    InterfaceDeclaration,
    InterfaceSurfaceDeclaration,
    reject_retired_interface_declarations,
    resolve_interface_routes,
    resolve_interface_surfaces,
)
from stackemic.adapters.sdk.endpoint_definitions import (
    ResolvedEndpointDefinition,
    resolve_endpoint_definitions,
)
from stackemic.adapters.sdk.refresh import FactoryRoutes
from stackemic.adapters.sdk.stack_documentation import stack_documentation_for_route
from stackemic.core.contracts.config import ConfigGraph, RouteSpec, StackSpec


def _route(
    route_id: str,
    owner: str,
    method_name: str,
    *,
    http_method: str = "GET",
    path: str | None = None,
    stack_name: str | None = None,
    stack_scope_id: str | None = None,
):
    return RouteSpec(
        id=route_id,
        owner=owner,
        path=path or f"/{owner.lower()}/{method_name}",
        http_method=http_method,
        method_name=method_name,
        stack_name=stack_name,
        stack_scope_id=stack_scope_id,
    )


def _graph(
    *routes,
    stacks: tuple[StackSpec, ...] = (),
    factories: tuple[FactoryRoutes, ...] = (),
):
    graph = ConfigGraph(defer_hash=True)
    for route in routes:
        graph.add_route(route)
    for spec in stacks:
        graph.add_stack(spec)
    return SimpleNamespace(routes=tuple(graph.iter_routes()), config=graph, factories=factories)


def _factory(name: str, *route_ids: str, module: str = "app", refreshable: bool = True):
    return FactoryRoutes(
        key=f"{module}.{name}",
        name=name,
        refreshable=refreshable,
        route_ids=frozenset(route_ids),
    )


def _resolve(
    ctx,
    endpoints=None,
    *,
    interface="cli",
    surface_name="review",
    extension_fields=(),
):
    return resolve_endpoint_definitions(
        ctx,
        endpoints,
        interface=interface,
        surface_name=surface_name,
        extension_fields=extension_fields,
    )


TRACKER_SPEC = StackSpec(name="Tracker", primary="Task", stack_scope_id="scope-tracker")


def test_extend_overrides_only_selected_endpoints_without_mutating_input():
    route = _route("global:Task:get:GET:/task/get", "Task", "get")
    extra = _route("global:Task:post:POST:/task/post", "Task", "post", http_method="POST")
    ctx = _graph(route, extra)
    overrides = {"Task.get": {"name": "tasks.find"}}
    result = resolve_endpoint_definitions(
        ctx, ["Task.get"], extend=overrides, interface="cli", surface_name="default"
    )
    assert len(result) == 1
    assert result[0].route is route
    assert result[0].definition["name"] == "tasks.find"
    assert overrides == {"Task.get": {"name": "tasks.find"}}
    with pytest.raises(ValueError, match="not selected"):
        resolve_endpoint_definitions(
            ctx,
            ["Task.get"],
            extend={"Task.post": {"name": "tasks.add"}},
            interface="cli",
            surface_name="default",
        )
    with pytest.raises(TypeError, match="unknown option"):
        resolve_endpoint_definitions(
            ctx,
            ["Task.get"],
            extend={"Task.get": {"resource": "tasks://all"}},
            interface="cli",
            surface_name="default",
        )


def test_extend_tags_append_to_endpoint_tags():
    route = _route("global:Task:get:GET:/task/get", "Task", "get")
    ctx = _graph(route)
    result = resolve_endpoint_definitions(
        ctx,
        {"Task.get": {"tags": ["a", "b"]}},
        extend={"Task.get": {"tags": ["b", "c"]}},
        interface="cli",
        surface_name="default",
    )
    assert result[0].definition["tags"] == ("a", "b", "c")


def test_common_layers_between_endpoints_and_extend():
    route = _route("global:Task:get:GET:/task/get", "Task", "get")
    ctx = _graph(route)
    result = resolve_endpoint_definitions(
        ctx,
        {"Task.get": {"tags": ["a"], "summary": "base", "access": "public"}},
        common={
            "Task.get": {
                "tags": ["b"],
                "summary": {"append": "more"},
                "arguments": {"id": {"description": "one", "hidden": False}},
            }
        },
        extend={
            "Task.get": {
                "tags": ["c"],
                "access": "required",
                "arguments": {"id": {"description": {"append": "two"}}},
            }
        },
        interface="cli",
        surface_name="default",
    )
    definition = result[0].definition
    assert definition["tags"] == ("a", "b", "c")
    assert definition["summary"] == "base\n\nmore"
    assert definition["access"] == "required"
    assert definition["arguments"]["id"] == {
        "description": "one\n\ntwo",
        "hidden": False,
    }
    with pytest.raises(ValueError, match="common selector 'Task.get' is not selected"):
        resolve_endpoint_definitions(
            _graph(route, _route("global:Task:post:POST:/task/post", "Task", "post")),
            ["Task.post"],
            common={"Task.get": {}},
            interface="cli",
            surface_name="default",
        )


def test_common_rejects_native_keys():
    route = _route("global:Task:get:GET:/task/get", "Task", "get")
    with pytest.raises(
        TypeError, match="'command' is native to the cli adapter. Put it in extend."
    ):
        resolve_endpoint_definitions(
            _graph(route),
            common={"Task.get": {"command": "tasks get"}},
            interface="cli",
            surface_name="default",
            extension_fields=("command",),
        )


def test_stack_documentation_scoped_homonyms_and_shared_scope():
    a = StackSpec(
        name="Tracker",
        primary="Task",
        stack_scope_id="a",
        doc={"summary": "A", "description": "A body"},
    )
    b = StackSpec(
        name="Tracker",
        primary="Task",
        stack_scope_id="b",
        doc={"summary": "B", "description": "B body"},
    )
    route = _route(
        "b:Task:get:GET:/task/get", "Task", "get", stack_name="Tracker", stack_scope_id="b"
    )
    assert stack_documentation_for_route(_graph(route, stacks=(a, b)), route) == (
        b.id,
        "B",
        "B body",
    )
    other = StackSpec(name="Other", primary="Task", stack_scope_id="b")
    assert stack_documentation_for_route(_graph(route, stacks=(b, other)), route) == (
        b.id,
        "B",
        "B body",
    )
    assert stack_documentation_for_route(_graph(route, stacks=(a,)), route) is None


def test_stack_documentation_ambiguous_unscoped_and_empty_docs():
    first = StackSpec(name="Tracker", primary="Task")
    second = StackSpec(name="Tracker", primary="Task", stack_scope_id="other")
    route = _route("global:Task:get:GET:/task/get", "Task", "get", stack_name="Tracker")
    assert stack_documentation_for_route(_graph(route, stacks=(first,)), route) == (
        first.id,
        "",
        "",
    )
    assert stack_documentation_for_route(_graph(route, stacks=(second,)), route) is None
    ambiguous = SimpleNamespace(
        config=SimpleNamespace(
            stacks={"one": first, "two": StackSpec(name="Tracker", primary="Other")}
        )
    )
    assert stack_documentation_for_route(ambiguous, route) is None
    assert (
        stack_documentation_for_route(
            _graph(route, stacks=(first,)), _route("global:Task:other:GET:/other", "Task", "other")
        )
        is None
    )


class TestMembershipGrammar:
    def test_omitted_membership_selects_all_routes_in_canonical_order(self):
        task_post = _route("global:Task:post:POST:/task/post", "Task", "post", http_method="POST")
        task_get = _route("global:Task:get:GET:/task/get", "Task", "get")
        ctx = _graph(task_post, task_get)

        resolved = _resolve(ctx)

        assert [item.route for item in resolved] == [task_get, task_post]
        assert [item.definition for item in resolved] == [{}, {}]
        assert resolved[0].route is task_get
        assert resolved[1].route is task_post

    @pytest.mark.parametrize("empty", [{}, [], ()])
    def test_explicit_empty_endpoints_select_nothing(self, empty):
        ctx = _graph(_route("global:Task:get:GET:/task/get", "Task", "get"))

        assert _resolve(ctx, empty) == ()

    def test_wildcard_override_in_any_order(self):
        get = _route("global:Task:get:GET:/task/get", "Task", "get")
        post = _route("global:Task:post:POST:/task/post", "Task", "post", http_method="POST")
        ctx = _graph(post, get)
        for selectors in (
            ["*", {"Task.post": {"name": "tasks.create"}}],
            [{"Task.post": {"name": "tasks.create"}}, "*"],
            {"*": {}, "Task.post": {"name": "tasks.create"}},
        ):
            assert [(item.route, dict(item.definition)) for item in _resolve(ctx, selectors)] == [
                (get, {}),
                (post, {"name": "tasks.create"}),
            ]

    @pytest.mark.parametrize(
        "selectors", [["*", "*"], [{"*": {"name": "x"}}], ["Task.*.*"], [".*"]]
    )
    def test_invalid_wildcards_report_surface(self, selectors):
        ctx = _graph(_route("global:Task:get:GET:/task/get", "Task", "get"))
        with pytest.raises((TypeError, ValueError), match="cli.*review"):
            _resolve(ctx, selectors)

    def test_authored_order_does_not_change_canonical_order(self):
        task_post = _route("global:Task:post:POST:/task/post", "Task", "post", http_method="POST")
        task_get = _route("global:Task:get:GET:/task/get", "Task", "get")
        ctx = _graph(task_post, task_get)

        resolved = _resolve(ctx, {"Task.post": {}, "Task.get": {}})

        assert [item.route for item in resolved] == [task_get, task_post]


class TestEndpointSelectors:
    def test_qualified_owner_method_selector_resolves(self):
        task_post = _route("global:Task:post:POST:/task/post", "Task", "post", http_method="POST")
        task_get = _route("global:Task:get:GET:/task/get", "Task", "get")
        ctx = _graph(task_post, task_get)

        resolved = _resolve(ctx, {"Task.post": {}})

        assert [item.route for item in resolved] == [task_post]

    def test_exact_route_id_selector_resolves(self):
        task_post = _route("global:Task:post:POST:/task/post", "Task", "post", http_method="POST")
        ctx = _graph(task_post)

        resolved = _resolve(ctx, {"global:Task:post:POST:/task/post": {"name": "tasks.create"}})

        assert [item.route for item in resolved] == [task_post]
        assert resolved[0].definition == {"name": "tasks.create"}

    def test_ambiguous_qualified_selector_reports_sorted_route_ids(self):
        scoped_b = _route(
            "scope-b:Task:post:POST:/b/task/post",
            "Task",
            "post",
            http_method="POST",
            path="/b/task/post",
            stack_name="B",
            stack_scope_id="scope-b",
        )
        scoped_a = _route(
            "scope-a:Task:post:POST:/a/task/post",
            "Task",
            "post",
            http_method="POST",
            path="/a/task/post",
            stack_name="A",
            stack_scope_id="scope-a",
        )
        ctx = _graph(scoped_b, scoped_a)

        with pytest.raises(ValueError) as excinfo:
            _resolve(ctx, {"Task.post": {}})

        message = str(excinfo.value)
        assert "scope-a:Task:post:POST:/a/task/post" in message
        assert "scope-b:Task:post:POST:/b/task/post" in message
        assert message.index("scope-a:") < message.index("scope-b:")

    def test_bare_method_selector_is_rejected(self):
        ctx = _graph(_route("global:Task:get:GET:/task/get", "Task", "get"))

        with pytest.raises(ValueError, match="Unknown cli endpoint selector 'get'"):
            _resolve(ctx, {"get": {}})

    def test_selector_matching_is_case_sensitive(self):
        ctx = _graph(_route("global:Task:get:GET:/task/get", "Task", "get"))

        with pytest.raises(ValueError, match="Unknown cli endpoint selector 'task.get'"):
            _resolve(ctx, {"task.get": {}})

    def test_unknown_selector_error_names_interface_and_surface(self):
        ctx = _graph(_route("global:Task:get:GET:/task/get", "Task", "get"))

        with pytest.raises(ValueError, match="'review'") as excinfo:
            _resolve(ctx, {"Billing.run": {}}, interface="mcp", surface_name="review")

        assert "Billing.run" in str(excinfo.value)

    def test_duplicate_selectors_resolving_to_one_route_are_rejected(self):
        ctx = _graph(_route("global:Task:post:POST:/task/post", "Task", "post", http_method="POST"))

        with pytest.raises(ValueError, match="Duplicate cli endpoint selector"):
            _resolve(
                ctx,
                {
                    "Task.post": {},
                    "global:Task:post:POST:/task/post": {"name": "tasks.create"},
                },
            )


class TestEndpointContainerShapes:
    @pytest.mark.parametrize(
        "value",
        [
            {"Task.post"},
            {"Task.post": {}}.keys(),
            b"Task.post",
            42,
            ("Task.post", {}),
            [_route("global:Task:get:GET:/task/get", "Task", "get")],
            [lambda: None],
            (entry for entry in ["Task.get"]),
            [{}],
            [{"Task.get": {}, "Task.post": {}}],
            [("Task.get", {})],
            [{"Task.get": "rename"}],
            [{5: {}}],
        ],
    )
    def test_invalid_endpoints_containers_are_rejected(self, value):
        ctx = _graph(_route("global:Task:get:GET:/task/get", "Task", "get"))

        with pytest.raises(TypeError):
            _resolve(ctx, value)

    @pytest.mark.parametrize("value", [None, "rename", 5, [], ("a",)])
    def test_endpoint_values_must_be_dictionaries(self, value):
        ctx = _graph(_route("global:Task:get:GET:/task/get", "Task", "get"))

        with pytest.raises(TypeError, match="must map to a dictionary"):
            _resolve(ctx, {"Task.get": value})

    def test_endpoint_selectors_must_be_strings(self):
        ctx = _graph(_route("global:Task:get:GET:/task/get", "Task", "get"))

        with pytest.raises(TypeError, match="selectors must be strings"):
            _resolve(ctx, {5: {}})

    def test_sequence_entries_must_be_strings_or_single_entry_dictionaries(self):
        ctx = _graph(_route("global:Task:get:GET:/task/get", "Task", "get"))

        with pytest.raises(
            TypeError, match="selector strings or single-entry selector dictionaries"
        ):
            _resolve(ctx, ["Task.get", 5])

    def test_bare_string_selector_resolves_with_empty_definition(self):
        ctx = _graph(_route("global:Task:get:GET:/task/get", "Task", "get"))

        resolved = _resolve(ctx, "Task.get")

        assert [item.route for item in resolved] == [ctx.routes[0]]
        assert resolved[0].definition == {}

    def test_string_shorthand_resolves_with_empty_definitions(self):
        ctx = _graph(_route("global:Task:get:GET:/task/get", "Task", "get"))

        resolved = _resolve(ctx, ["Task.get"])

        assert [item.route for item in resolved] == [ctx.routes[0]]
        assert resolved[0].definition == {}

    def test_single_entry_dictionaries_in_sequences_resolve(self):
        ctx = _graph(_route("global:Task:get:GET:/task/get", "Task", "get"))

        resolved = _resolve(ctx, [{"Task.get": {"name": "tasks.list"}}])

        assert [item.route for item in resolved] == [ctx.routes[0]]
        assert resolved[0].definition == {"name": "tasks.list"}

    def test_mixed_sequence_selects_strings_and_dictionaries_in_canonical_order(self):
        task_post = _route("global:Task:post:POST:/task/post", "Task", "post", http_method="POST")
        task_get = _route("global:Task:get:GET:/task/get", "Task", "get")
        ctx = _graph(task_post, task_get)

        resolved = _resolve(ctx, [{"Task.post": {"name": "tasks.create"}}, "Task.get"])

        assert [item.route for item in resolved] == [task_get, task_post]
        assert [item.definition for item in resolved] == [{}, {"name": "tasks.create"}]

    def test_sequence_records_are_validated_before_selectors_resolve(self):
        ctx = _graph(_route("global:Task:get:GET:/task/get", "Task", "get"))

        with pytest.raises(TypeError, match="unknown option 'kind'"):
            _resolve(ctx, [{"Unknown.method": {"kind": "tool"}}])

    def test_extension_fields_extend_accepted_options(self):
        ctx = _graph(_route("global:Task:get:GET:/task/get", "Task", "get"))

        resolved = _resolve(
            ctx,
            {"Task.get": {"output": "json"}},
            extension_fields=("output",),
        )

        assert resolved[0].definition == {"output": "json"}

        with pytest.raises(TypeError, match="unknown option 'group'"):
            _resolve(ctx, {"Task.get": {"group": "tasks"}}, extension_fields=("output",))

    def test_unknown_top_level_field_is_rejected(self):
        ctx = _graph(_route("global:Task:get:GET:/task/get", "Task", "get"))

        with pytest.raises(TypeError, match="unknown option 'kind'"):
            _resolve(ctx, {"Task.get": {"kind": "tool"}})

    def test_removed_adapter_namespace_is_rejected(self):
        ctx = _graph(_route("global:Task:get:GET:/task/get", "Task", "get"))

        with pytest.raises(TypeError, match="unknown option 'adapters'"):
            _resolve(ctx, {"Task.get": {"adapters": {"cli": {"output": "json"}}}})


class TestStackSelectors:
    def test_stack_name_selects_scope_routes_in_canonical_order(self):
        member_post = _route(
            "scope-tracker:Task:post:POST:/task/post",
            "Task",
            "post",
            http_method="POST",
            stack_name="Tracker",
            stack_scope_id="scope-tracker",
        )
        member_get = _route(
            "scope-tracker:Task:get:GET:/task/get",
            "Task",
            "get",
            stack_name="Tracker",
            stack_scope_id="scope-tracker",
        )
        outside = _route("global:User:get:GET:/user/get", "User", "get")
        ctx = _graph(member_post, outside, member_get, stacks=(TRACKER_SPEC,))

        resolved = _resolve(ctx, "Tracker.*")

        assert [item.route for item in resolved] == [member_get, member_post]

    def test_stack_union_selects_all_member_routes(self):
        alpha_spec = StackSpec(name="Alpha", primary="Task", stack_scope_id="scope-a")
        beta_spec = StackSpec(name="Beta", primary="Task", stack_scope_id="scope-b")
        beta_route = _route(
            "scope-b:Task:get:GET:/b/task/get",
            "Task",
            "get",
            path="/b/task/get",
            stack_name="Beta",
            stack_scope_id="scope-b",
        )
        alpha_route = _route(
            "scope-a:Task:get:GET:/a/task/get",
            "Task",
            "get",
            path="/a/task/get",
            stack_name="Alpha",
            stack_scope_id="scope-a",
        )
        ctx = _graph(beta_route, alpha_route, stacks=(alpha_spec, beta_spec))

        resolved = _resolve(ctx, ["Alpha.*", "Beta.*"])

        assert [item.route for item in resolved] == [alpha_route, beta_route]

    def test_exact_stack_id_wins_over_shared_name(self):
        scope_b = StackSpec(name="Tracker", primary="Task", stack_scope_id="scope-b")
        scope_a = StackSpec(name="Tracker", primary="Task", stack_scope_id="scope-a")
        route_b = _route(
            "scope-b:Task:get:GET:/b/task/get",
            "Task",
            "get",
            path="/b/task/get",
            stack_name="Tracker",
            stack_scope_id="scope-b",
        )
        route_a = _route(
            "scope-a:Task:get:GET:/a/task/get",
            "Task",
            "get",
            path="/a/task/get",
            stack_name="Tracker",
            stack_scope_id="scope-a",
        )
        ctx = _graph(route_b, route_a, stacks=(scope_b, scope_a))

        resolved = _resolve(ctx, "scope-a:Tracker.*")

        assert [item.route for item in resolved] == [route_a]

    def test_ambiguous_stack_name_reports_matching_ids(self):
        scope_b = StackSpec(name="Tracker", primary="Task", stack_scope_id="scope-b")
        scope_a = StackSpec(name="Tracker", primary="Task", stack_scope_id="scope-a")
        ctx = _graph(stacks=(scope_b, scope_a))

        with pytest.raises(ValueError) as excinfo:
            _resolve(ctx, "Tracker.*")

        message = str(excinfo.value)
        assert "scope-a:Tracker" in message
        assert "scope-b:Tracker" in message
        assert message.index("scope-a:Tracker") < message.index("scope-b:Tracker")

    def test_unknown_stack_selector_names_interface(self):
        ctx = _graph(_route("global:Task:get:GET:/task/get", "Task", "get"))

        with pytest.raises(
            ValueError, match="Unknown cli surface 'review' Stack or Factory selector 'Billing'"
        ):
            _resolve(ctx, "Billing.*")

    def test_empty_mounted_stack_is_known_and_selects_no_routes(self):
        empty_spec = StackSpec(name="Empty", primary="Task", stack_scope_id="scope-empty")
        ctx = _graph(stacks=(empty_spec,))

        assert _resolve(ctx, "Empty.*") == ()

    def test_repeated_stack_alias_selectors_are_rejected(self):
        ctx = _graph(
            _route(
                "scope-tracker:Task:get:GET:/task/get",
                "Task",
                "get",
                stack_name="Tracker",
                stack_scope_id="scope-tracker",
            ),
            stacks=(TRACKER_SPEC,),
        )

        with pytest.raises(
            ValueError, match="Repeated cli surface 'review' Stack selector 'scope-tracker:Tracker'"
        ):
            _resolve(ctx, ["Tracker.*", "scope-tracker:Tracker.*"])

    def test_overlapping_distinct_stack_selections_are_not_errors(self):
        alpha_spec = StackSpec(name="Alpha", primary="Task", stack_scope_id="scope-shared")
        beta_spec = StackSpec(name="Beta", primary="Task", stack_scope_id="scope-shared")
        shared_get = _route(
            "scope-shared:Task:get:GET:/task/get",
            "Task",
            "get",
            stack_name="Alpha",
            stack_scope_id="scope-shared",
        )
        shared_post = _route(
            "scope-shared:Task:post:POST:/task/post",
            "Task",
            "post",
            http_method="POST",
            stack_name="Alpha",
            stack_scope_id="scope-shared",
        )
        ctx = _graph(shared_post, shared_get, stacks=(alpha_spec, beta_spec))

        resolved = _resolve(ctx, ["Alpha.*", "Beta.*"])

        assert [item.route for item in resolved] == [shared_get, shared_post]


class TestFactorySelectors:
    @staticmethod
    def _routes():
        base = _route("global:Base:read:GET:/base/read", "Base", "read", stack_name="Base")
        alpha = _route(
            "scope-alpha:AlphaOp:call:GET:/ops/alpha",
            "AlphaOp",
            "call",
            path="/ops/alpha",
            stack_name="AlphaOp",
            stack_scope_id="scope-alpha",
        )
        beta = _route(
            "scope-beta:BetaOp:call:GET:/ops/beta",
            "BetaOp",
            "call",
            path="/ops/beta",
            stack_name="BetaOp",
            stack_scope_id="scope-beta",
        )
        return base, alpha, beta

    def test_factory_name_selects_every_route_it_generates_in_canonical_order(self):
        base, alpha, beta = self._routes()
        ops = _factory("Ops", beta.id, alpha.id)
        ctx = _graph(beta, base, alpha, factories=(ops,))

        resolved = _resolve(ctx, ["Base.read", "Ops.*"])

        assert [item.route for item in resolved] == [base, alpha, beta]
        assert [item.definition for item in resolved] == [{}, {}, {}]

    def test_plain_factory_selects_its_routes(self):
        base, alpha, beta = self._routes()
        ctx = _graph(base, alpha, beta, factories=(_factory("Ops", alpha.id, refreshable=False),))

        assert [item.route for item in _resolve(ctx, "Ops.*")] == [alpha]

    def test_factory_key_selects_the_factory(self):
        base, alpha, beta = self._routes()
        ctx = _graph(
            base,
            alpha,
            beta,
            factories=(
                _factory("Ops", alpha.id, module="one"),
                _factory("Ops", beta.id, module="two"),
            ),
        )

        assert [item.route for item in _resolve(ctx, "two.Ops.*")] == [beta]

    def test_factory_without_routes_selects_nothing(self):
        base, _alpha, _beta = self._routes()
        ctx = _graph(base, factories=(_factory("Ops"),))

        assert _resolve(ctx, "Ops.*") == ()

    def test_stack_and_factory_with_one_name_are_ambiguous(self):
        base, alpha, _beta = self._routes()
        ctx = _graph(
            base,
            alpha,
            stacks=(StackSpec(name="Ops", primary="Task", stack_scope_id="scope-ops"),),
            factories=(_factory("Ops", alpha.id),),
        )

        with pytest.raises(ValueError) as excinfo:
            _resolve(ctx, "Ops.*")

        message = str(excinfo.value)
        assert "Ambiguous cli surface 'review' selector 'Ops.*'" in message
        assert "Stack scope-ops:Ops" in message
        assert "Factory app.Ops" in message

    def test_two_factories_with_one_name_are_ambiguous(self):
        base, alpha, beta = self._routes()
        ctx = _graph(
            base,
            alpha,
            beta,
            factories=(
                _factory("Ops", beta.id, module="two"),
                _factory("Ops", alpha.id, module="one"),
            ),
        )

        with pytest.raises(ValueError) as excinfo:
            _resolve(ctx, "Ops.*")

        message = str(excinfo.value)
        assert "Factory one.Ops" in message
        assert "Factory two.Ops" in message
        assert message.index("one.Ops") < message.index("two.Ops")

    def test_repeated_factory_alias_selectors_are_rejected(self):
        base, alpha, _beta = self._routes()
        ctx = _graph(base, alpha, factories=(_factory("Ops", alpha.id),))

        with pytest.raises(
            ValueError, match="Repeated cli surface 'review' Factory selector 'app.Ops'"
        ):
            _resolve(ctx, ["Ops.*", "app.Ops.*"])

    def test_factory_expansion_accepts_only_empty_options(self):
        base, alpha, _beta = self._routes()
        ctx = _graph(base, alpha, factories=(_factory("Ops", alpha.id),))

        with pytest.raises(TypeError, match="accepts only an empty options dictionary"):
            _resolve(ctx, {"Ops.*": {"name": "ops"}})

    def test_exact_endpoint_overrides_a_factory_selected_default(self):
        base, alpha, beta = self._routes()
        ctx = _graph(base, alpha, beta, factories=(_factory("Ops", alpha.id, beta.id),))

        resolved = _resolve(ctx, ["Ops.*", {"AlphaOp.call": {"enabled": False}}])

        assert [item.definition for item in resolved] == [{"enabled": False}, {}]


class TestUnionSemantics:
    def test_scoped_hybrid_and_root_routes_share_stack_scope(self):
        scoped = _route(
            "scope-tracker:Task:get:GET:/task/get", "Task", "get", stack_scope_id="scope-tracker"
        )
        hybrid = _route(
            "scope-tracker:Comment:get:GET:/comment/get",
            "Comment",
            "get",
            stack_scope_id="scope-tracker",
        )
        outside = _route("global:Task:post:POST:/task/post", "Task", "post")
        ctx = _graph(outside, hybrid, scoped, stacks=(TRACKER_SPEC,))
        assert {item.route.id for item in _resolve(ctx, "Tracker.*")} == {scoped.id, hybrid.id}

    def test_expansion_and_endpoints_form_exhaustive_union(self):
        tracker_post = _route(
            "scope-tracker:Task:post:POST:/task/post",
            "Task",
            "post",
            http_method="POST",
            stack_name="Tracker",
            stack_scope_id="scope-tracker",
        )
        tracker_get = _route(
            "scope-tracker:Task:get:GET:/task/get",
            "Task",
            "get",
            stack_name="Tracker",
            stack_scope_id="scope-tracker",
        )
        user_get = _route("global:User:get:GET:/user/get", "User", "get")
        ctx = _graph(tracker_post, user_get, tracker_get, stacks=(TRACKER_SPEC,))

        resolved = _resolve(ctx, ["Tracker.*", {"User.get": {"name": "users.identity"}}])

        assert [item.route for item in resolved] == [user_get, tracker_get, tracker_post]
        assert [item.definition for item in resolved] == [
            {"name": "users.identity"},
            {},
            {},
        ]

    def test_explicit_endpoint_dictionary_overrides_stack_selected_default(self):
        tracker_get = _route(
            "scope-tracker:Task:get:GET:/task/get",
            "Task",
            "get",
            stack_name="Tracker",
            stack_scope_id="scope-tracker",
        )
        ctx = _graph(tracker_get, stacks=(TRACKER_SPEC,))

        resolved = _resolve(ctx, ["Tracker.*", {"Task.get": {"enabled": False}}])

        assert [item.route for item in resolved] == [tracker_get]
        assert resolved[0].definition == {"enabled": False}

    def test_bare_string_selector_joins_stack_union(self):
        tracker_get = _route(
            "scope-tracker:Task:get:GET:/task/get",
            "Task",
            "get",
            stack_name="Tracker",
            stack_scope_id="scope-tracker",
        )
        user_get = _route("global:User:get:GET:/user/get", "User", "get")
        ctx = _graph(user_get, tracker_get, stacks=(TRACKER_SPEC,))

        resolved = _resolve(ctx, ["User.get", "Tracker.*"])

        assert [item.route for item in resolved] == [user_get, tracker_get]
        assert [item.definition for item in resolved] == [{}, {}]

    def test_mixed_sequence_joins_stack_union(self):
        tracker_post = _route(
            "scope-tracker:Task:post:POST:/task/post",
            "Task",
            "post",
            http_method="POST",
            stack_name="Tracker",
            stack_scope_id="scope-tracker",
        )
        tracker_get = _route(
            "scope-tracker:Task:get:GET:/task/get",
            "Task",
            "get",
            stack_name="Tracker",
            stack_scope_id="scope-tracker",
        )
        user_get = _route("global:User:get:GET:/user/get", "User", "get")
        ctx = _graph(tracker_post, user_get, tracker_get, stacks=(TRACKER_SPEC,))

        resolved = _resolve(
            ctx,
            ["User.get", "Tracker.*", {"Task.post": {"name": "tasks.create"}}],
        )

        assert [item.route for item in resolved] == [user_get, tracker_get, tracker_post]
        assert [item.definition for item in resolved] == [
            {},
            {},
            {"name": "tasks.create"},
        ]

    def test_mixed_sequence_aliases_resolving_to_one_route_are_rejected(self):
        task_post = _route("global:Task:post:POST:/task/post", "Task", "post", http_method="POST")
        ctx = _graph(task_post)

        with pytest.raises(ValueError, match="Duplicate cli endpoint selector"):
            _resolve(ctx, ["Task.post", {"global:Task:post:POST:/task/post": {}}])

    def test_stack_expansion_selects_its_routes(self):
        tracker_get = _route(
            "scope-tracker:Task:get:GET:/task/get",
            "Task",
            "get",
            stack_name="Tracker",
            stack_scope_id="scope-tracker",
        )
        ctx = _graph(tracker_get, stacks=(TRACKER_SPEC,))

        resolved = _resolve(ctx, "Tracker.*")

        assert [item.route for item in resolved] == [tracker_get]
        assert resolved[0].definition == {}


class TestWebSocketRejection:
    def test_websocket_route_is_rejected_through_default_all(self):
        socket = _route(
            "global:Feed:watch:WEBSOCKET:/feed/watch",
            "Feed",
            "watch",
            http_method="WEBSOCKET",
            path="/feed/watch",
        )
        ctx = _graph(socket)

        with pytest.raises(
            ValueError, match="WebSocket route 'global:Feed:watch:WEBSOCKET:/feed/watch'"
        ):
            _resolve(ctx, interface="cli", surface_name="review")

    def test_websocket_route_is_rejected_when_explicitly_selected(self):
        socket = _route(
            "global:Feed:watch:WEBSOCKET:/feed/watch",
            "Feed",
            "watch",
            http_method="WEBSOCKET",
            path="/feed/watch",
        )
        ctx = _graph(socket)

        with pytest.raises(ValueError, match="cli surface 'review'"):
            _resolve(ctx, {"Feed.watch": {}})


def _file_route():
    return SimpleNamespace(
        id="global:Files:get:GET:/files/get",
        owner="Files",
        method_name="get",
        http_method="GET",
        returns_file=True,
    )


class TestHttpOnlyRoutesOptIn:
    def test_http_only_routes_are_kept_when_requested(self):
        socket = _route(
            "global:Feed:watch:WEBSOCKET:/feed/watch",
            "Feed",
            "watch",
            http_method="WEBSOCKET",
            path="/feed/watch",
        )
        download = _file_route()
        ctx = SimpleNamespace(routes=(socket, download), config=None, factories=())

        resolved = resolve_endpoint_definitions(
            ctx,
            None,
            interface="clients",
            surface_name="browser",
            include_http_only_routes=True,
        )

        assert {item.route.id for item in resolved} == {socket.id, download.id}

    def test_file_route_is_rejected_by_default(self):
        ctx = SimpleNamespace(routes=(_file_route(),), config=None, factories=())

        with pytest.raises(ValueError, match="file route 'global:Files:get:GET:/files/get'"):
            _resolve(ctx)


class TestSnapshotIsolation:
    def test_records_are_frozen_and_retain_original_route_reference(self):
        import dataclasses

        task_get = _route("global:Task:get:GET:/task/get", "Task", "get")
        ctx = _graph(task_get)

        resolved = _resolve(ctx, {"Task.get": {"name": "tasks.list"}})

        assert isinstance(resolved[0], ResolvedEndpointDefinition)
        assert resolved[0].route is task_get
        with pytest.raises(dataclasses.FrozenInstanceError):
            resolved[0].definition = MappingProxyType({})

    def test_returned_definitions_are_read_only(self):
        ctx = _graph(_route("global:Task:get:GET:/task/get", "Task", "get"))

        resolved = _resolve(ctx, {"Task.get": {"name": "tasks.list"}})

        with pytest.raises(TypeError):
            resolved[0].definition["name"] = "other"

    def test_caller_containers_are_snapshotted_without_mutation(self):
        ctx = _graph(_route("global:Task:get:GET:/task/get", "Task", "get"))
        definition = {"arguments": {"done": {"hidden": True}}}
        authored = {"Task.get": definition}

        resolved = _resolve(ctx, authored)
        definition["arguments"]["done"]["late"] = True

        assert "late" not in resolved[0].definition["arguments"]["done"]
        assert "access" not in authored["Task.get"]
        assert authored["Task.get"] == {"arguments": {"done": {"hidden": True, "late": True}}}
        assert definition is authored["Task.get"]

    def test_sequence_definitions_are_snapshotted_without_mutation(self):
        ctx = _graph(_route("global:Task:get:GET:/task/get", "Task", "get"))
        definition = {"arguments": {"done": {"hidden": True}}}
        authored = [{"Task.get": definition}]

        resolved = _resolve(ctx, authored)
        definition["arguments"]["done"]["late"] = True

        assert "late" not in resolved[0].definition["arguments"]["done"]
        assert resolved[0].definition["arguments"]["done"] == {"hidden": True}
        assert definition == {"arguments": {"done": {"hidden": True, "late": True}}}

    def test_argument_defaults_keep_types_and_are_isolated_across_reused_definitions(self):
        ctx = _graph(_route("global:Task:get:GET:/task/get", "Task", "get"))
        default = {"nested": ["seed"]}
        authored = {
            "Task.get": {
                "arguments": {
                    "state": {"default": default},
                }
            }
        }

        cli = _resolve(ctx, authored, interface="cli")
        mcp = _resolve(ctx, authored, interface="mcp")
        default["nested"].append("author-change")
        cli_default = cli[0].definition["arguments"]["state"]["default"]
        mcp_default = mcp[0].definition["arguments"]["state"]["default"]

        assert isinstance(cli_default, dict)
        assert isinstance(cli_default["nested"], list)
        assert cli_default == {"nested": ["seed"]}
        assert mcp_default == {"nested": ["seed"]}
        assert cli_default is not mcp_default
        assert cli_default["nested"] is not mcp_default["nested"]


class TestRetiredGraphInterfaceDeclarations:
    def test_cli_mcp_declarations_are_rejected(self):
        cli_route = replace(
            _route("global:Task:get:GET:/task/get", "Task", "get"),
            interfaces={"cli": (InterfaceDeclaration("cli", "command", "default"),)},
        )
        interface_routes = resolve_interface_routes((cli_route,))
        surfaces = resolve_interface_surfaces((), (cli_route,))

        with pytest.raises(ValueError, match=r"api\.typer\.application"):
            reject_retired_interface_declarations(interface_routes, surfaces)

        roots = (InterfaceSurfaceDeclaration("mcp", "server", "main"),)
        surface_map = resolve_interface_surfaces(roots, ())

        with pytest.raises(ValueError, match=r"api\.fastmcp\.server"):
            reject_retired_interface_declarations({}, surface_map)

    def test_other_interface_declarations_remain_supported(self):
        webhook_route = replace(
            _route("global:Feed:ping:GET:/feed/ping", "Feed", "ping"),
            interfaces={"webhook": (InterfaceDeclaration("webhook", "surface", "ops"),)},
        )
        roots = (InterfaceSurfaceDeclaration("webhook", "surface", "ops"),)

        interface_routes = resolve_interface_routes((webhook_route,))
        surfaces = resolve_interface_surfaces(roots, (webhook_route,))

        assert "webhook" in interface_routes
        assert surfaces["webhook"][0].explicit is True
        reject_retired_interface_declarations(interface_routes, surfaces)
