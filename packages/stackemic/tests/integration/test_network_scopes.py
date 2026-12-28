from __future__ import annotations

import pytest
from stackemic import GET, BaseModel, Stack, network
from stackemic.files import Files
from stackemic.mesh import NetworkConfigError

from ._network_helpers import make_app, make_network


class Plain(BaseModel):
    __tablename__ = "scope_plain"
    title: str = ""


class Shared(BaseModel):
    __tablename__ = "scope_shared"
    __network__ = "multi_writer"
    title: str = ""


class Stranger(BaseModel):
    __tablename__ = "scope_stranger"
    title: str = ""


PlainStack = type("PlainStack", (Stack(Plain),), {})
SharedStack = type("SharedStack", (Stack(Shared),), {})


class ComposedChild(BaseModel):
    __tablename__ = "scope_composed_children"
    title: str = ""


class ComposedParent(Stack(BaseModel, ComposedChild)):
    __tablename__ = "scope_composed_parents"
    title: str


class Loose(BaseModel):
    title: str = ""


class LooseStack(Stack(Loose)):
    @GET("loose", auth=False)
    def loose(self) -> dict[str, str]:
        return {}


class RoutesOnly(Stack(BaseModel)):
    @GET("ping", auth=False)
    def ping(self) -> dict[str, str]:
        return {}


class DeclaredWithoutTable(Stack(BaseModel)):
    __route__ = "declared-without-table"
    __network__ = "multi_writer"

    @GET("ping", auth=False)
    def ping(self) -> dict[str, str]:
        return {}


class Sweeper(BaseModel):
    __tablename__ = "scope_sweepers"
    title: str = ""

    @network(name="scope.undeclared")
    async def undeclared(self) -> None:
        return None

    @network(name="scope.declared", scope="local")
    async def declared(self) -> None:
        return None


SweeperStack = type("SweeperStack", (Stack(Sweeper),), {})


def _network_task_scope(app, name):
    spec = next(item for item in app.config.network_tasks.values() if item.name == name)
    return None if spec.scope is None else (spec.scope.value, spec.scope.source)


def _spec(app, model):
    name = f"{model.__module__}.{model.__qualname__}"
    return next(spec for spec in app.config.models.values() if spec.qualified_name == name)


def _scope(app, model):
    network = _spec(app, model).network
    return None if network is None else (network.value, network.source)


def test_a_model_without_a_declaration_follows_the_mode(tmp_path):
    app = make_app(tmp_path, "a", network=make_network(), stacks=[PlainStack, SharedStack])
    assert _scope(app, Plain) == ("local", "mode")
    assert _scope(app, Shared) == ("multi_writer", "declared")


def test_a_deployment_override_beats_the_declaration(tmp_path):
    network = make_network(scopes={Shared: "local"})
    app = make_app(tmp_path, "a", network=network, stacks=[SharedStack])
    assert _scope(app, Shared) == ("local", "override")


def test_the_network_mode_gives_the_network_form_to_undeclared_items(tmp_path):
    app = make_app(tmp_path, "a", network=make_network(scope="network"), stacks=[PlainStack])
    assert _scope(app, Plain) == ("multi_writer", "mode")
    network = app.config.network
    assert network.file_scope("data", "a.txt") == "multi_writer"
    assert network.file_scope("roaming", "a.txt") == "multi_writer"
    assert network.file_scope("config", "a.txt") == "local"
    assert app.config.to_dict()["network"]["mode"] == "network"


@pytest.mark.parametrize(("stack", "model"), [(RoutesOnly, BaseModel), (LooseStack, Loose)])
def test_the_network_mode_keeps_a_model_without_a_table_local(tmp_path, stack, model):
    app = make_app(tmp_path, "a", network=make_network(scope="network"), stacks=[PlainStack, stack])
    assert _scope(app, model) == ("local", "mode")
    assert _scope(app, Plain) == ("multi_writer", "mode")
    replicated = {name for name in app.network.replication_plan.tables if name[0] != "_"}
    assert replicated == {"scope_plain"}


def test_the_network_mode_shares_every_table_of_a_composed_stack(tmp_path):
    app = make_app(tmp_path, "a", network=make_network(scope="network"), stacks=[ComposedParent])
    assert _scope(app, ComposedParent) == ("multi_writer", "mode")
    assert _scope(app, ComposedChild) == ("multi_writer", "mode")
    replicated = {name for name in app.network.replication_plan.tables if name[0] != "_"}
    assert replicated == {"scope_composed_parents", "scope_composed_children"}


@pytest.mark.parametrize("scope", ["local", "network"])
def test_a_declared_scope_on_a_model_without_a_table_is_refused(tmp_path, scope):
    with pytest.raises(NetworkConfigError, match="not a mounted persisted model"):
        make_app(tmp_path, "a", network=make_network(scope=scope), stacks=[DeclaredWithoutTable])


def test_a_local_folder_of_a_shared_location_is_local(tmp_path):
    app = make_app(
        tmp_path,
        "a",
        network=make_network(scope="network"),
        stacks=[PlainStack],
        files=Files(network={"data/cache": "local"}),
    )
    assert app.config.network.file_scope("data", "cache/a.txt") == "local"
    assert app.config.network.file_scope("data", "notes/a.txt") == "multi_writer"


def test_an_application_without_a_network_has_no_scopes(tmp_path):
    app = make_app(tmp_path, "a", network=None, stacks=[SharedStack])
    assert app.config.network is None
    assert _spec(app, Shared).network is None
    assert "network" not in app.config.to_dict()


def test_an_override_key_that_is_not_mounted_is_refused(tmp_path):
    with pytest.raises(NetworkConfigError, match="not a mounted model"):
        make_app(
            tmp_path, "a", network=make_network(scopes={Stranger: "owner"}), stacks=[PlainStack]
        )


def test_a_network_task_follows_the_mode_and_its_declaration(tmp_path):
    local = make_app(tmp_path, "a", network=make_network(), stacks=[SweeperStack])
    assert _network_task_scope(local, "scope.undeclared") == ("local", "mode")
    assert _network_task_scope(local, "scope.declared") == ("local", "declared")
    network = make_app(tmp_path, "b", network=make_network(scope="network"), stacks=[SweeperStack])
    assert _network_task_scope(network, "scope.undeclared") == ("network", "mode")
    assert _network_task_scope(network, "scope.declared") == ("local", "declared")


def test_a_network_task_override_beats_the_declaration_and_the_mode(tmp_path):
    network = make_network(
        scope="network", scopes={Sweeper.declared: "network", Sweeper.undeclared: "local"}
    )
    app = make_app(tmp_path, "a", network=network, stacks=[SweeperStack])
    assert _network_task_scope(app, "scope.declared") == ("network", "override")
    assert _network_task_scope(app, "scope.undeclared") == ("local", "override")


def test_an_application_without_a_network_has_no_network_task_scope(tmp_path):
    app = make_app(tmp_path, "a", network=None, stacks=[SweeperStack])
    assert _network_task_scope(app, "scope.declared") is None


def test_a_network_task_override_must_be_local_or_network():
    with pytest.raises(NetworkConfigError, match="network task scope"):
        make_network(scopes={Sweeper.undeclared: "gpu"})
