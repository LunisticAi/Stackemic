"""Plugin tables carry a network policy and enter the schema and the replication plan."""

from __future__ import annotations

import pytest
from sqlalchemy import Column, Integer, MetaData, String, Table, inspect
from stackemic.mesh import LocalNetwork, NetworkConfigError
from stackemic.plugins.sdk import PluginContext, PluginContribution, PluginTable
from stackemic.runtime.boot.schema_startup import initialize_managed_schema_if_needed

from ._network_helpers import make_app, make_network


def _table(name: str, *, with_id: bool = True) -> Table:
    columns = [Column("value", Integer, nullable=True)]
    columns.insert(0, Column("id" if with_id else "key", String(36), primary_key=True))
    return Table(name, MetaData(), *columns)


class _TablePlugin:
    def __init__(self, name: str, *tables: PluginTable) -> None:
        self.name = name
        self._tables = tables

    def build(self, ctx: PluginContext) -> PluginContribution:
        if ctx.phase == "model":
            return PluginContribution(runtime_build_required=True)
        return PluginContribution(tables=self._tables)


def test_a_local_plugin_table_is_created_under_bootstrap(tmp_path) -> None:
    table = _table("plugin_local_state")
    app = make_app(
        tmp_path,
        "local",
        network=None,
        plugins=[_TablePlugin("local", PluginTable(table, "local"))],
    )
    try:
        initialize_managed_schema_if_needed(app)
        assert "plugin_local_state" in inspect(app.database_runtime.engine).get_table_names()
    finally:
        app.database_runtime.engine.dispose()


def test_a_multi_writer_plugin_table_enters_the_replication_plan(tmp_path) -> None:
    table = _table("plugin_shared_state")
    local = _table("plugin_private_state")
    app = make_app(
        tmp_path,
        "shared",
        network=make_network(LocalNetwork()),
        plugins=[
            _TablePlugin("shared", PluginTable(table, "multi_writer"), PluginTable(local, "local"))
        ],
    )
    try:
        entry = app.network.replication_plan.get("plugin_shared_state")
        assert entry.policy == "multi_writer"
        assert entry.model is None
        assert entry.table is table
        assert app.network.replication_plan.get("plugin_private_state") is None
    finally:
        app.database_runtime.engine.dispose()


def test_a_replicated_plugin_table_without_id_is_refused(tmp_path) -> None:
    table = _table("plugin_keyless_state", with_id=False)
    with pytest.raises(NetworkConfigError, match="'id'"):
        make_app(
            tmp_path,
            "keyless",
            network=make_network(LocalNetwork()),
            plugins=[_TablePlugin("keyless", PluginTable(table, "multi_writer"))],
        )


def test_two_plugins_with_different_tables_of_one_name_are_refused(tmp_path) -> None:
    first = _table("plugin_clash_state")
    second = _table("plugin_clash_state")
    with pytest.raises(ValueError, match="plugin_clash_state"):
        app = make_app(
            tmp_path,
            "clash",
            network=None,
            plugins=[
                _TablePlugin("one", PluginTable(first, "local")),
                _TablePlugin("two", PluginTable(second, "local")),
            ],
        )
        try:
            initialize_managed_schema_if_needed(app)
        finally:
            app.database_runtime.engine.dispose()
