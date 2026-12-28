from __future__ import annotations

from dataclasses import FrozenInstanceError
from typing import ClassVar

import pytest
from sqlalchemy import Column, MetaData, String, Table
from stackemic.mesh import NetworkConfigError
from stackemic.plugins.manager import PluginManager
from stackemic.plugins.sdk import (
    ChangeHook,
    ConfiguredPlugin,
    ConfiguredRecord,
    NetworkTask,
    PluginContext,
    PluginContribution,
    PluginScope,
    PluginTable,
    PrivateMethodBinding,
    is_plugin_instance,
    option,
    plugin_options,
)


class _PluginImpl:
    name = "demo"

    def build(self, ctx: PluginContext) -> PluginContribution:
        return PluginContribution()


class _Options(ConfiguredRecord):
    required: str
    enabled: bool = True


class _WithFactory(ConfiguredRecord):
    tags: list[str] = option(default_factory=list)


class _WithClassVar(ConfiguredRecord):
    marker: ClassVar[str] = "x"
    value: str = "ok"


class _Validated(ConfiguredRecord):
    size: int

    def validate_options(self) -> None:
        if self.size < 0:
            raise ValueError("size must be >= 0")


class _Plugin(ConfiguredPlugin, name="demo"):
    enabled: bool = True

    def build(self, ctx: PluginContext) -> PluginContribution:
        return PluginContribution()


def test_plugin_scope_shape() -> None:
    scope = PluginScope(kind="stack", id="users", name="users", stack_name="users")
    assert scope.kind == "stack"
    assert scope.id == "users"
    assert scope.name == "users"
    assert scope.stack_name == "users"


def test_plugin_context_shape() -> None:
    scope = PluginScope(kind="app", id="app", name="app")
    ctx = PluginContext(
        app=object(),
        scope=scope,
        phase="runtime",
        database_backend="sqlite",
        base_model=object,
        project_key=None,
        adapter_names=("starlette",),
        primary_adapter_name="starlette",
    )
    assert ctx.scope == scope
    assert ctx.phase == "runtime"


def test_plugin_contribution_defaults_are_frozen() -> None:
    contribution = PluginContribution()
    assert contribution.model_augmentations == ()
    assert contribution.tables == ()
    assert contribution.on_change == ()
    assert contribution.network_tasks == ()
    assert contribution.forwarded_headers == ()
    assert contribution.adapter_extensions == {}
    assert contribution.private_method_bindings == ()
    try:
        contribution.middlewares = ()
    except FrozenInstanceError:
        pass
    else:
        raise AssertionError("PluginContribution must be frozen")


def test_plugin_table_requires_a_table_and_a_known_network_policy() -> None:
    table = Table("plugin_owned", MetaData(), Column("id", String, primary_key=True))
    assert PluginTable(table, "local").network == "local"
    assert PluginTable(table, network="multi_writer").table is table
    with pytest.raises(TypeError, match="Table"):
        PluginTable("plugin_owned", "local")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="network"):
        PluginTable(table, "everywhere")  # type: ignore[arg-type]
    assert PluginTable(table).network is None
    with pytest.raises(ValueError, match="network"):
        PluginTable(table, "shared")  # type: ignore[arg-type]


def test_change_hook_checks_run_and_tables() -> None:
    hook = ChangeHook(run=lambda change: None, tables=("a", "b"))
    assert hook.matches("a") and not hook.matches("c")
    assert ChangeHook(run=lambda change: None).matches("anything")
    with pytest.raises(TypeError, match="callable"):
        ChangeHook(run="no")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="tables"):
        ChangeHook(run=lambda change: None, tables=())
    with pytest.raises(ValueError, match="tables"):
        ChangeHook(run=lambda change: None, tables=("a", 1))  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="tables"):
        ChangeHook(run=lambda change: None, tables=["a"])  # type: ignore[arg-type]


def test_network_task_checks_name_run_and_permission() -> None:
    async def run(lease) -> None:
        return None

    assert NetworkTask("worker.one", run).permission is None
    assert NetworkTask("worker", run, permission="runner").permission == "runner"
    with pytest.raises(ValueError, match="name"):
        NetworkTask("Bad Name", run)
    with pytest.raises(TypeError, match="callable"):
        NetworkTask("worker", "no")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="permission"):
        NetworkTask("worker", run, permission="Bad Name")


def test_network_task_checks_network_and_ttl() -> None:
    async def run(lease) -> None:
        return None

    default = NetworkTask("worker", run)
    assert (default.scope, default.ttl_seconds) == (None, 30.0)
    assert NetworkTask("worker", run, scope="network", ttl_seconds=5).scope == "network"
    assert NetworkTask("worker", run, scope="local").scope == "local"
    with pytest.raises(NetworkConfigError, match="network task scope"):
        NetworkTask("worker", run, scope="owner")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="ttl_seconds"):
        NetworkTask("worker", run, ttl_seconds=0.5)


def test_plugin_manager_collects_tables_hooks_network_tasks_and_headers() -> None:
    table = Table("plugin_owned", MetaData(), Column("id", String, primary_key=True))
    hook = ChangeHook(run=lambda change: None)

    async def run(lease) -> None:
        return None

    task = NetworkTask("worker", run)

    class _Collecting:
        name = "collecting"

        def build(self, ctx: PluginContext) -> PluginContribution:
            return PluginContribution(
                tables=(PluginTable(table, "local"), PluginTable(table, "local")),
                on_change=(hook,),
                network_tasks=(task,),
                forwarded_headers=("Idempotency-Key", "X-Trace"),
            )

    manager = PluginManager([_Collecting()])
    manager.build(
        object(),
        database_backend="sqlite",
        base_model=object,
        project_key="app",
        adapter_names=("starlette",),
        primary_adapter_name="starlette",
    )
    assert [item.table for item in manager.plugin_tables()] == [table]
    assert manager.change_hooks() == (hook,)
    assert manager.network_tasks() == (task,)
    assert manager.forwarded_headers() == frozenset({"idempotency-key", "x-trace"})


def _build_manager(*contributions: PluginContribution) -> PluginManager:
    plugins = []
    for index, contribution in enumerate(contributions):
        plugin = type(
            f"P{index}",
            (),
            {"name": f"p{index}", "build": lambda self, ctx, value=contribution: value},
        )()
        plugins.append(plugin)
    manager = PluginManager(plugins)
    manager.build(
        object(),
        database_backend="sqlite",
        base_model=object,
        project_key="app",
        adapter_names=("starlette",),
        primary_adapter_name="starlette",
    )
    return manager


def test_plugin_manager_refuses_duplicates_and_bad_header_names() -> None:
    async def run(lease) -> None:
        return None

    first = Table("same", MetaData(), Column("id", String, primary_key=True))
    second = Table("same", MetaData(), Column("id", String, primary_key=True))
    with pytest.raises(ValueError, match="same"):
        _build_manager(
            PluginContribution(tables=(PluginTable(first, "local"),)),
            PluginContribution(tables=(PluginTable(second, "local"),)),
        ).plugin_tables()
    with pytest.raises(ValueError, match="worker"):
        _build_manager(
            PluginContribution(network_tasks=(NetworkTask("worker", run),)),
            PluginContribution(network_tasks=(NetworkTask("worker", run),)),
        ).network_tasks()
    with pytest.raises(ValueError, match="header"):
        _build_manager(PluginContribution(forwarded_headers=("bad header",))).forwarded_headers()


def test_private_method_binding_is_frozen_and_requires_exact_callables() -> None:
    def operation() -> None:
        return None

    binding = PrivateMethodBinding(
        methods=(operation,),
        bind=lambda _private: None,
    )
    assert binding.methods == (operation,)
    assert binding.allow_cross_scope is False
    with pytest.raises(FrozenInstanceError):
        binding.methods = ()  # type: ignore[misc]
    with pytest.raises(TypeError, match="tuple"):
        PrivateMethodBinding(
            methods=[operation],  # type: ignore[arg-type]
            bind=lambda _private: None,
        )
    with pytest.raises(TypeError, match="allow_cross_scope"):
        PrivateMethodBinding(
            methods=(operation,),
            bind=lambda _private: None,
            allow_cross_scope="false",  # type: ignore[arg-type]
        )


def test_is_plugin_instance() -> None:
    assert is_plugin_instance(_PluginImpl())
    assert not is_plugin_instance(object())


def test_generated_constructor_and_required_field() -> None:
    with pytest.raises(TypeError):
        _Options()
    obj = _Options(required="x")
    assert obj.required == "x"
    assert obj.enabled is True


def test_default_factory_isolation() -> None:
    a = _WithFactory()
    b = _WithFactory()
    a.tags.append("x")
    assert b.tags == []


def test_unknown_options_rejected() -> None:
    with pytest.raises(TypeError):
        _Options(required="x", nope=True)


def test_mutable_default_rejected() -> None:
    with pytest.raises(TypeError):

        class _Bad(ConfiguredRecord):
            items: list[str] = []


def test_classvar_excluded_from_options() -> None:
    obj = _WithClassVar()
    assert obj.value == "ok"
    assert obj.marker == "x"


def test_validate_options_hook() -> None:
    _Validated(size=0)
    with pytest.raises(ValueError):
        _Validated(size=-1)


def test_configured_plugin_name_and_freeze() -> None:
    p = _Plugin()
    assert _Plugin.name == "demo"
    with pytest.raises(TypeError):
        p.enabled = False


def test_plugin_options_payload() -> None:
    p = _Plugin(enabled=False)
    assert plugin_options(p) == {"enabled": False}


def test_option_default_does_not_become_required() -> None:
    class _Defaulted(ConfiguredRecord):
        trail: str = option(default="x")

    obj = _Defaulted()
    assert obj.trail == "x"


def test_option_without_default_stays_required() -> None:
    class _Required(ConfiguredRecord):
        actor: str = option()

    with pytest.raises(TypeError):
        _Required()
