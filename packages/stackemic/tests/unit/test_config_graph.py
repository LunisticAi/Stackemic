"""Tests for ConfigGraph."""

import pytest
from stackemic.core.contracts.config import (
    ConfigGraph,
    FieldSpec,
    FileScopeSpec,
    JobSpec,
    ModelSpec,
    NetworkScopeSpec,
    NetworkSpec,
    NetworkTaskSpec,
    RouteOptions,
    RouteSpec,
    StackSpec,
)
from stackemic.core.contracts.interfaces import InterfaceDeclaration, InterfaceSurfaceDeclaration


class TestFieldSpec:
    def test_basic_creation(self):
        field = FieldSpec(name="id", type="int")
        assert field.name == "id"
        assert field.type == "int"
        assert field.required is True
        assert field.default is None

    def test_optional_field(self):
        field = FieldSpec(name="bio", type="str", required=False, default="")
        assert field.required is False
        assert field.default == ""

    def test_with_constraints(self):
        field = FieldSpec(
            name="age",
            type="int",
            constraints={"ge": 0, "le": 150},
        )
        assert field.constraints["ge"] == 0
        assert field.constraints["le"] == 150

    def test_to_dict(self):
        field = FieldSpec(name="name", type="str", default="Anonymous")
        d = field.to_dict()
        assert d["name"] == "name"
        assert d["type"] == "str"
        assert d["required"] is True
        assert d["default"] == "Anonymous"


class TestRouteOptions:
    def test_default_query_is_none(self):
        opts = RouteOptions()
        assert opts.query is None

    def test_query_serialization(self):
        opts = RouteOptions(query={"select": ["id", "name"], "order_by": "name"})
        d = opts.to_dict()
        assert d["query"] == {"select": ["id", "name"], "order_by": "name"}

    def test_query_not_in_dict_when_none(self):
        opts = RouteOptions()
        d = opts.to_dict()
        assert "query" not in d

    def test_query_empty_dict(self):
        opts = RouteOptions(query={})
        d = opts.to_dict()
        assert d["query"] == {}


class TestRouteSpecResilience:
    def test_resilience_in_route_options(self):
        route = RouteSpec(
            id="",
            path="/orders",
            http_method="GET",
            method_name="list",
            owner="Order",
            options=RouteOptions(
                policies={
                    "resilience": {
                        "enabled": True,
                        "timeout_seconds": 3,
                        "max_concurrency": 2,
                    }
                }
            ),
        )
        d = route.to_dict()
        assert d["options"]["policies"]["resilience"]["timeout_seconds"] == 3
        assert d["options"]["policies"]["resilience"]["max_concurrency"] == 2

    def test_resilience_disabled_in_route_options(self):
        route = RouteSpec(
            id="",
            path="/reports",
            http_method="GET",
            method_name="export",
            owner="Report",
            options=RouteOptions(policies={"resilience": {"enabled": False}}),
        )
        d = route.to_dict()
        assert d["options"]["policies"]["resilience"]["enabled"] is False

    def test_resilience_with_timeout_in_route_options(self):
        route = RouteSpec(
            id="",
            path="/search",
            http_method="GET",
            method_name="search",
            owner="Search",
            options=RouteOptions(policies={"resilience": {"enabled": True, "timeout_seconds": 30}}),
        )
        d = route.to_dict()
        assert d["options"]["policies"]["resilience"]["timeout_seconds"] == 30


class TestRouteSpec:
    def test_basic_creation(self):
        route = RouteSpec(
            id="",
            path="/users",
            http_method="GET",
            method_name="list",
            owner="User",
        )
        assert route.path == "/users"
        assert route.http_method == "GET"
        assert route.stream is False
        assert route.validation is True
        # ID is auto-generated
        assert route.id == "global:User:list:GET:/users"

    def test_qualified_scope_owns_route_identity(self):
        route = RouteSpec(
            id="",
            path="/users",
            http_method="GET",
            method_name="list",
            owner="User",
            owner_model_id="example.accounts.User",
            stack_scope_id="accounts",
        )

        assert route.id == "accounts:example.accounts.User:list:GET:/users"

    def test_streaming_route(self):
        route = RouteSpec(
            id="",
            path="/chat",
            http_method="POST",
            method_name="stream",
            owner="Chat",
            options=RouteOptions(stream=True),
        )
        assert route.stream is True

    def test_with_permissions(self):
        route = RouteSpec(
            id="",
            path="/admin",
            http_method="GET",
            method_name="dashboard",
            owner="Admin",
            options=RouteOptions(
                policies={"auth": {"enabled": True, "permissions": ["admin:read"]}}
            ),
        )
        assert route.permissions == ["admin:read"]

    def test_sort_key(self):
        route = RouteSpec(
            id="",
            path="/users/{id}",
            http_method="GET",
            method_name="get_by_id",
            owner="User",
        )
        assert route.sort_key == (
            "global",
            "User",
            "/users/{id}",
            "GET",
            "get_by_id",
        )

    def test_to_dict(self):
        route = RouteSpec(
            id="",
            path="/users",
            http_method="POST",
            method_name="create",
            owner="User",
            interfaces={"mcp": (InterfaceDeclaration("mcp", "tool", "default", "users.create"),)},
            options=RouteOptions(policies={"rate_limit": {"enabled": True, "limit": "10/minute"}}),
        )
        d = route.to_dict()
        assert d["path"] == "/users"
        assert d["http_method"] == "POST"
        assert d["interfaces"]["mcp"][0]["kind"] == "tool"
        assert d["options"]["policies"]["rate_limit"]["limit"] == "10/minute"

    def test_query_option_serialization(self):
        route = RouteSpec(
            id="",
            path="/users",
            http_method="GET",
            method_name="search",
            owner="User",
            options=RouteOptions(query={"select": ["id", "name"]}),
        )
        d = route.to_dict()
        assert d["options"]["query"] == {"select": ["id", "name"]}

    def test_query_option_omitted_when_none(self):
        route = RouteSpec(
            id="",
            path="/users",
            http_method="GET",
            method_name="list",
            owner="User",
        )
        d = route.to_dict()
        assert "query" not in d["options"]

    def test_to_dict_includes_stack_scope(self):
        route = RouteSpec(
            id="",
            path="/users",
            http_method="GET",
            method_name="list",
            owner="User",
            stack_name="UserStack",
            stack_scope_id="stack_abc",
        )
        d = route.to_dict()
        assert d["stack_name"] == "UserStack"
        assert d["stack_scope_id"] == "stack_abc"


class TestModelSpec:
    def test_basic_creation(self):
        spec = ModelSpec(name="User", tablename="users")
        assert spec.name == "User"
        assert spec.tablename == "users"
        assert spec.fields == []

    def test_with_fields(self):
        fields = [
            FieldSpec(name="id", type="int"),
            FieldSpec(name="name", type="str"),
        ]
        spec = ModelSpec(name="User", tablename="users", fields=fields)
        assert len(spec.fields) == 2

    def test_to_dict(self):
        spec = ModelSpec(
            name="User",
            tablename="users",
            fields=[FieldSpec(name="id", type="int")],
            enums={"status": ["active", "inactive"]},
        )
        d = spec.to_dict()
        assert d["name"] == "User"
        assert d["tablename"] == "users"
        assert len(d["fields"]) == 1
        assert d["enums"]["status"] == ["active", "inactive"]

    def test_to_dict_includes_vector_spec_when_present(self):
        spec = ModelSpec(
            name="DocumentChunk",
            tablename="document_chunks",
            vector={"metric": "l2", "embedding": {"field": "embedding", "dimension": 384}},
        )

        d = spec.to_dict()
        assert d["vector"] == {
            "metric": "l2",
            "embedding": {"field": "embedding", "dimension": 384},
        }


class TestStackSpec:
    def test_stack_doc_serialization_hash_and_isolation(self):
        first = StackSpec(name="Task", primary="Task")
        second = StackSpec(name="Task", primary="Task")
        second.doc["summary"] = "Track work"
        first_graph = ConfigGraph()
        second_graph = ConfigGraph()
        first_graph.add_stack(first)
        second_graph.add_stack(second)

        assert first.doc == {"summary": "", "description": ""}
        assert first_graph.to_dict()["stacks"][first.id]["doc"] == first.doc
        assert second_graph.to_dict()["stacks"][second.id]["doc"] == second.doc
        assert first_graph.hash != second_graph.hash
        exported = second_graph.to_dict()
        exported["stacks"][second.id]["doc"]["summary"] = "changed"
        assert second.doc["summary"] == "Track work"

    def test_basic_creation(self):
        spec = StackSpec(name="UserStack", primary="User")
        assert spec.name == "UserStack"
        assert spec.primary == "User"
        assert spec.models == []

    def test_with_models(self):
        spec = StackSpec(
            name="UserStack",
            primary="User",
            ingestions=["User", "Profile", "UserExtension"],
            models=["User", "Profile"],
            constellations=["UserExtension"],
            plugins=["TimestampsPlugin"],
            surfaces=["UserSurface"],
            policy_defaults={"auth": {"enabled": True}},
        )
        assert spec.ingestions == ["User", "Profile", "UserExtension"]
        assert spec.models == ["User", "Profile"]
        assert spec.constellations == ["UserExtension"]
        assert spec.plugins == ["TimestampsPlugin"]
        assert spec.surfaces == ["UserSurface"]


class TestConfigGraph:
    def test_empty_creation(self):
        config = ConfigGraph()
        assert config.config_version == 2
        assert config.generated_at != ""
        assert config.hash != ""
        assert config.models == {}
        assert config.routes == []

    def test_add_model(self):
        config = ConfigGraph()
        initial_hash = config.hash

        model = ModelSpec(name="User", tablename="users")
        config.add_model(model)

        assert "global:User" in config.models
        assert config.hash != initial_hash

    def test_same_named_models_use_qualified_scope_identity(self):
        config = ConfigGraph()
        first = ModelSpec(
            name="User",
            qualified_name="example.accounts.User",
            tablename="account_users",
        )
        second = ModelSpec(
            name="User",
            qualified_name="example.billing.User",
            tablename="billing_users",
        )

        config.add_model(first)
        config.add_model(second)

        assert set(config.models) == {
            "global:example.accounts.User",
            "global:example.billing.User",
        }

    def test_duplicate_model_identity_is_rejected(self):
        config = ConfigGraph()
        model = ModelSpec(
            name="User",
            qualified_name="example.accounts.User",
            tablename="users",
        )
        config.add_model(model)

        with pytest.raises(ValueError, match="Duplicate model identity"):
            config.add_model(model)

    def test_add_route(self):
        config = ConfigGraph()
        initial_hash = config.hash

        route = RouteSpec(
            id="",
            path="/users",
            http_method="GET",
            method_name="list",
            owner="User",
        )
        config.add_route(route)

        assert len(config.routes) == 1
        assert config.hash != initial_hash

    def test_duplicate_route_identity_and_transport_are_rejected(self):
        config = ConfigGraph()
        first = RouteSpec(
            id="",
            owner="User",
            owner_model_id="example.accounts.User",
            path="/users",
            http_method="GET",
            method_name="list",
            stack_scope_id="accounts",
        )
        config.add_route(first)

        with pytest.raises(ValueError, match="Duplicate route identity"):
            config.add_route(first)

        collision = RouteSpec(
            id="",
            owner="User",
            owner_model_id="example.billing.User",
            path="/users",
            http_method="GET",
            method_name="list",
            stack_scope_id="billing",
        )
        with pytest.raises(ValueError, match="Duplicate route transport"):
            config.add_route(collision)

    def test_hash_deterministic(self):
        # Create two identical configs
        config1 = ConfigGraph(generated_at="2024-01-01T00:00:00Z")
        config1.add_model(ModelSpec(name="User", tablename="users"))
        config1.add_route(
            RouteSpec(id="", path="/users", http_method="GET", method_name="list", owner="User")
        )

        config2 = ConfigGraph(generated_at="2024-01-01T00:00:00Z")
        config2.add_model(ModelSpec(name="User", tablename="users"))
        config2.add_route(
            RouteSpec(id="", path="/users", http_method="GET", method_name="list", owner="User")
        )

        assert config1.hash == config2.hash

    def test_interface_surface_order_does_not_change_hash(self):
        first = InterfaceSurfaceDeclaration("mcp", "server", "first")
        second = InterfaceSurfaceDeclaration("mcp", "server", "second")
        config1 = ConfigGraph(generated_at="2024-01-01T00:00:00Z")
        config1.set_interface_surfaces((first, second))
        config2 = ConfigGraph(generated_at="2024-01-01T00:00:00Z")
        config2.set_interface_surfaces((second, first))

        assert config1.hash == config2.hash
        assert [surface["target"] for surface in config2.to_dict()["interfaces"]] == [
            "first",
            "second",
        ]

    def test_routes_sorted_in_output(self):
        config = ConfigGraph()
        # Add routes out of order
        config.routes = [
            RouteSpec(id="", path="/z", http_method="GET", method_name="z", owner="Z"),
            RouteSpec(id="", path="/a", http_method="GET", method_name="a", owner="A"),
        ]

        d = config.to_dict()
        # Should be sorted by sort_key (owner, path, http_method, method_name)
        assert d["routes"][0]["owner"] == "A"
        assert d["routes"][1]["owner"] == "Z"

    def test_to_dict(self):
        config = ConfigGraph()
        config.add_model(ModelSpec(name="User", tablename="users"))
        config.add_stack(StackSpec(name="Main", primary="User"))

        d = config.to_dict()
        assert "config_version" in d
        assert "generated_at" in d
        assert "hash" in d
        assert "models" in d
        assert "routes" in d
        assert "stacks" in d

    def test_get_handler(self):
        def my_handler():
            pass

        config = ConfigGraph()
        route = RouteSpec(
            id="",
            path="/users",
            http_method="GET",
            method_name="list",
            owner="User",
            handler=my_handler,
        )
        config.add_route(route)

        assert config.get_handler(route.id) is my_handler

    def test_get_route_by_id(self):
        config = ConfigGraph()
        route = RouteSpec(
            id="",
            path="/users",
            http_method="GET",
            method_name="list",
            owner="User",
        )
        config.add_route(route)

        found = config.get_route_by_id(route.id)
        assert found is route

    def test_iter_routes(self):
        config = ConfigGraph()
        config.routes = [
            RouteSpec(id="", path="/z", http_method="GET", method_name="z", owner="Z"),
            RouteSpec(id="", path="/a", http_method="GET", method_name="a", owner="A"),
        ]

        routes = config.iter_routes()
        # Should be sorted
        assert routes[0].owner == "A"
        assert routes[1].owner == "Z"


def _job(job_id="m.A:run", **kwargs):
    return JobSpec(
        id=job_id, owner="A", method_name="run", stack_name="S", path="/__job__/A/run", **kwargs
    )


def _handler():
    return None


def _network_task(network_task_id="m.A:sweep", name="a.sweep", **kwargs):
    return NetworkTaskSpec(
        id=network_task_id,
        owner="A",
        method_name="sweep",
        stack_name="S",
        path="/__network__/A/sweep",
        name=name,
        **kwargs,
    )


class TestNetworkRecords:
    def test_a_graph_without_jobs_and_network_keeps_its_hash(self):
        plain = ConfigGraph()
        plain.add_model(ModelSpec(name="User", tablename="users"))
        assert "jobs" not in plain.to_dict()
        assert "network" not in plain.to_dict()
        assert "network" not in plain.models["global:User"].to_dict()
        same = ConfigGraph()
        same.add_model(ModelSpec(name="User", tablename="users"))
        assert same.hash == plain.hash

    def test_adding_a_job_changes_the_hash_and_to_dict(self):
        config = ConfigGraph()
        before = config.hash
        config.add_job(_job(), _handler)
        assert config.hash != before
        assert [job["id"] for job in config.to_dict()["jobs"]] == ["m.A:run"]
        assert config.get_job_handler("m.A:run") is _handler

    def test_add_job_with_the_same_handler_keeps_one_record(self):
        config = ConfigGraph()
        config.add_job(_job(), _handler)
        config.add_job(_job(), _handler)
        assert len(config.jobs) == 1

    def test_add_job_with_another_handler_raises(self):
        config = ConfigGraph()
        config.add_job(_job(), _handler)
        with pytest.raises(ValueError, match="Duplicate durable job operation identity"):
            config.add_job(_job(), lambda: None)

    def test_a_graph_without_network_tasks_has_no_network_task_section(self):
        assert "network_tasks" not in ConfigGraph().to_dict()

    def test_adding_a_network_task_changes_the_hash_and_to_dict(self):
        config = ConfigGraph()
        before = config.hash
        config.add_network_task(_network_task(permission="runner", ttl_seconds=12.0), _handler)
        assert config.hash != before
        (record,) = config.to_dict()["network_tasks"]
        assert record == {
            "id": "m.A:sweep",
            "owner": "A",
            "method_name": "sweep",
            "stack_name": "S",
            "path": "/__network__/A/sweep",
            "name": "a.sweep",
            "ttl_seconds": 12.0,
            "permission": "runner",
        }
        assert config.get_network_task_handler("m.A:sweep") is _handler
        assert [item.id for item in config.iter_network_tasks()] == ["m.A:sweep"]

    def test_a_network_task_scope_changes_the_hash(self):
        config = ConfigGraph()
        config.add_network_task(_network_task(), _handler)
        before = config.hash
        config.network_tasks["m.A:sweep"].scope = NetworkScopeSpec("network", "mode")
        assert config.refresh_hash() != before
        assert config.to_dict()["network_tasks"][0]["scope"] == {
            "value": "network",
            "source": "mode",
        }

    def test_add_network_task_with_the_same_handler_keeps_one_record(self):
        config = ConfigGraph()
        config.add_network_task(_network_task(), _handler)
        config.add_network_task(_network_task(), _handler)
        assert len(config.network_tasks) == 1

    def test_add_network_task_with_another_handler_raises(self):
        config = ConfigGraph()
        config.add_network_task(_network_task(), _handler)
        with pytest.raises(ValueError, match="Duplicate network task operation identity"):
            config.add_network_task(_network_task(), lambda: None)

    def test_a_duplicate_network_task_name_raises(self):
        config = ConfigGraph()
        config.add_network_task(_network_task(), _handler)
        with pytest.raises(ValueError, match="Duplicate network task name: a.sweep"):
            config.add_network_task(_network_task("m.B:sweep"), lambda: None)

    def test_a_clone_keeps_the_network_task_handlers(self):
        config = ConfigGraph()
        config.add_network_task(_network_task(), _handler)
        assert config.clone().get_network_task_handler("m.A:sweep") is _handler

    def test_file_scope_picks_the_longest_folder_and_defaults_to_local(self):
        def scope(value):
            return NetworkScopeSpec(value, "declared")

        spec = NetworkSpec(
            mode="network",
            files=(
                FileScopeSpec("data", "", scope("multi_writer")),
                FileScopeSpec("data", "cache", scope("local")),
            ),
        )
        assert spec.file_scope("data", "notes/a.txt") == "multi_writer"
        assert spec.file_scope("data", "cache/a.txt") == "local"
        assert spec.file_scope("data", "cache") == "local"
        assert spec.file_scope("data", "cached/a.txt") == "multi_writer"
        assert spec.file_scope("config", "a.txt") == "local"
        assert spec.shared_locations() == ("data",)

    def test_set_network_is_part_of_the_hash_and_to_dict(self):
        config = ConfigGraph()
        before = config.hash
        config.set_network(NetworkSpec(mode="network"))
        assert config.hash != before
        assert config.to_dict()["network"]["mode"] == "network"


class TestStackJobsAndDeclaredScopes:
    def test_a_stack_records_one_job_spec_for_each_job_method(self):
        from stackemic import BaseModel, Every, Stack, job

        class JobStack(Stack(BaseModel)):
            @job
            async def plain(self) -> None:
                return None

            @job(schedule=Every(60), queue="gpu")
            async def tick(self) -> None:
                return None

        jobs = {spec.method_name: spec for spec in JobStack.get_config().iter_jobs()}
        assert set(jobs) == {"plain", "tick"}
        assert jobs["plain"].id == f"{JobStack.__module__}.{JobStack.__qualname__}:plain"
        assert jobs["plain"].schedule is None
        assert jobs["plain"].declared_queue is None
        assert jobs["tick"].schedule == Every(60).key
        assert jobs["tick"].declared_queue == "gpu"
        assert jobs["tick"].queue is None
        record = jobs["tick"].to_dict()
        assert record["declared_queue"] == "gpu"
        assert "declared_network" not in record

    def test_a_stack_records_one_network_task_spec_for_each_network_task_method(self):
        from stackemic import BaseModel, Stack, network

        class NetworkStack(Stack(BaseModel)):
            @network
            async def plain(self) -> None:
                return None

            @network(name="custom.tick", permission="runner", scope="local", ttl_seconds=9)
            async def tick(self) -> None:
                return None

        items = {spec.method_name: spec for spec in NetworkStack.get_config().iter_network_tasks()}
        assert set(items) == {"plain", "tick"}
        assert items["plain"].id == f"{NetworkStack.__module__}.{NetworkStack.__qualname__}:plain"
        assert items["plain"].name == "networkstack.plain"
        assert items["plain"].path == "/__network__/NetworkStack/plain"
        assert items["plain"].declared_scope is None and items["plain"].permission is None
        assert items["plain"].ttl_seconds == 30.0
        assert items["tick"].name == "custom.tick"
        assert items["tick"].permission == "runner"
        assert items["tick"].declared_scope == "local"
        assert items["tick"].ttl_seconds == 9.0
        assert items["tick"].scope is None

    def test_a_model_records_its_declared_network_scope(self):
        from stackemic.core.stacks.config_builder import build_model_spec

        class Owned:
            __tablename__ = "owned"
            __network__ = "owner"

        assert build_model_spec(Owned).declared_network == "owner"

    def test_a_vector_model_refuses_the_owner_scope(self):
        from stackemic.core.stacks.config_builder import build_model_spec
        from stackemic.mesh import NetworkConfigError
        from stackemic.vectors import Vector, VectorModel

        class OwnerVectors(VectorModel):
            __tablename__ = "owner_vectors"
            __network__ = "owner"

            embedding: Vector[3]

        with pytest.raises(NetworkConfigError):
            build_model_spec(OwnerVectors)


def _route(owner, path):
    return RouteSpec(id="", path=path, http_method="GET", method_name="read", owner=owner)


class TestReplacing:
    def test_replacing_swaps_one_owner_and_keeps_the_rest(self):
        surface = InterfaceSurfaceDeclaration("mcp", "server", "ops")
        network = NetworkSpec(mode="network")
        job_handler = object()
        task_handler = object()
        live = ConfigGraph()
        live.add_model(ModelSpec(name="Keep", tablename="keeps"))
        kept_route = _route("Keep", "/keep")
        replaced_route = _route("Old", "/old")
        live.add_route(kept_route)
        live.add_route(replaced_route)
        live.add_stack(StackSpec(name="KeepStack", primary="Keep"))
        live.add_stack(StackSpec(name="OldStack", primary="Old"))
        live.add_job(_job(), job_handler)
        live.add_network_task(_network_task(), task_handler)
        live.set_interface_surfaces((surface,))
        live.set_network(network)
        live_hash = live.hash
        live_route_ids = [route.id for route in live.routes]

        addition = ConfigGraph(defer_hash=True)
        added_route = _route("New", "/new")
        addition.add_route(added_route)
        addition.add_stack(StackSpec(name="NewStack", primary="New"))
        addition.refresh_hash()

        replaced = live.replacing(
            removed_route_ids=frozenset({replaced_route.id}),
            removed_model_ids=frozenset(),
            removed_stack_ids=frozenset({"global:OldStack"}),
            addition=addition,
        )

        assert {route.id for route in replaced.routes} == {kept_route.id, added_route.id}
        assert replaced.get_route_by_id(replaced_route.id) is None
        assert set(replaced.models) == set(live.models)
        assert set(replaced.stacks) == {"global:KeepStack", "global:NewStack"}
        assert replaced.get_job_handler("m.A:run") is job_handler
        assert replaced.get_network_task_handler("m.A:sweep") is task_handler
        assert replaced.interface_surfaces == (surface,)
        assert replaced.network is network
        assert replaced.hash != live_hash
        assert live.hash == live_hash
        assert [route.id for route in live.routes] == live_route_ids
        assert set(live.stacks) == {"global:KeepStack", "global:OldStack"}

    def test_replacing_rejects_a_transport_collision(self):
        live = ConfigGraph()
        live.add_route(_route("Keep", "/keep"))
        addition = ConfigGraph(defer_hash=True)
        addition.add_route(_route("Other", "/keep"))

        with pytest.raises(ValueError, match="Duplicate route transport"):
            live.replacing(
                removed_route_ids=frozenset(),
                removed_model_ids=frozenset(),
                removed_stack_ids=frozenset(),
                addition=addition,
            )
