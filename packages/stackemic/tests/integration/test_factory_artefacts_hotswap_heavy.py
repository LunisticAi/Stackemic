"""Heavy factory artefacts hotswap integration test.

Models Workbench command sources: multiple plugins, multiple commands,
and two commands sharing the same Python handler identity but different
command metadata. Uses Artefact exclusively.

Covers:
- Large factory with multiple plugins and commands
- Generated stack count, table names, route count, method names
- Field-driven selector resolution via Command.where(...).run(...)
- Hotswap metadata and factory manifest fields
- Stackemic init with factory creates routes, manifest, hotswap table
- Table creation and run persistence through SQLite
- Ambiguous and missing selector errors
"""

# Factory source bindings such as data, plugin, and command are injected by the metaclass.
# ruff: noqa: F821

from __future__ import annotations

import uuid
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import inspect as sa_inspect
from sqlalchemy import text
from stackemic import POST, Artefact, BaseModel, Factory, Stackemic
from stackemic.core.context.endpoint import (
    EndpointContext,
    clear_current_endpoint_context,
    set_current_endpoint_context,
)
from stackemic.core.contracts.config import RouteOptions, RouteSpec, TypeInfo
from stackemic.core.factories.expand import expand_factory
from stackemic.core.session import Session as _Session
from stackemic.databases import SQLite
from stackemic.tooling.testing.helpers import LifespanTestClient

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

PLUGIN_COUNT = 3
COMMAND_COUNT = 3


# ---------------------------------------------------------------------------
# Module-level Artefact — importable as Command
# ---------------------------------------------------------------------------


class Command(Artefact(BaseModel)):
    __tablename__ = "workbench_commands"
    slug: str
    handler: str

    @POST("run")
    def run(self, arguments):
        return self.ctx.workbench.run(
            command_slug=self.slug,
            args=arguments,
        )


# ---------------------------------------------------------------------------
# Factory definition
# ---------------------------------------------------------------------------


def _workbench_framework(*, plugin_count=PLUGIN_COUNT, command_count=COMMAND_COUNT):
    plugins = []
    for pi in range(plugin_count):
        commands = []
        for ci in range(command_count):
            handler = "handler_a" if ci < 2 else "handler_b"
            commands.append(
                SimpleNamespace(
                    name=f"Command{ci}",
                    slug=f"cmd_{ci}",
                    handler=handler,
                )
            )
        plugins.append(
            SimpleNamespace(
                name=f"Plugin{pi}",
                slug=f"workbench_plugin_{pi}",
                commands=commands,
            )
        )
    return SimpleNamespace(plugins=plugins)


class WorkbenchCommandFactory(Factory, hotswap=True):
    tag = "workbench"

    def load(self):
        return _workbench_framework()

    for plugin in data.plugins:
        for command in plugin.commands:

            class Command(Artefact(BaseModel)):
                __name__ = f"{plugin.name}{command.name}Cmd"
                __tablename__ = f"{plugin.slug}_{command.slug}_cmds"
                slug: str = f"{plugin.slug}_{command.slug}"
                handler: str

                @POST(f"plugins/{plugin.slug}/commands/{command.slug}/run")
                def run(self, arguments):
                    return self.ctx.workbench.run(
                        plugin_slug=plugin.slug,
                        command_slug=command.slug,
                        args=arguments,
                    )


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_context(app: Any) -> EndpointContext:
    spec = RouteSpec(
        id="test",
        owner="test",
        path="/test",
        http_method="POST",
        method_name="test",
        handler=lambda: None,
        type_info=TypeInfo(),
        options=RouteOptions(),
    )
    return EndpointContext(app=app, request=None, route_spec=spec)


class _Runtime:
    def __init__(self):
        self.run_calls = []

    def run(self, plugin_slug=None, command_slug=None, args=None):
        self.run_calls.append((plugin_slug, command_slug, args))
        return {"ran": True}


# ---------------------------------------------------------------------------
# Helper: build mock artefact stacks sharing Command's artefact_id
# ---------------------------------------------------------------------------


def _build_mock_stacks():
    art_meta = getattr(Command, "__stackemic_artefact__", None)
    assert art_meta is not None
    _artefact_id = art_meta["artefact_id"]

    stacks = []

    def _make_run(pi, ci):
        def run(self, arguments):
            return {"plugin": pi, "command": ci, "args": arguments}

        return run

    for pi in range(PLUGIN_COUNT):
        for ci in range(COMMAND_COUNT):
            handler = "handler_a" if ci < 2 else "handler_b"
            slug_val = f"workbench_plugin_{pi}_cmd_{ci}"

            stack = type(
                f"ExpandedCommand_{pi}_{ci}",
                (BaseModel,),
                {
                    "slug": slug_val,
                    "handler": handler,
                    "run": _make_run(pi, ci),
                    "__stackemic_factory__": {
                        "factory": "WorkbenchCommandFactory",
                        "tag": "workbench",
                        "template": "Command",
                        "env": {
                            "plugin": SimpleNamespace(slug=f"workbench_plugin_{pi}"),
                            "command": SimpleNamespace(slug=f"cmd_{ci}", handler=handler),
                        },
                    },
                    "__stackemic_artefact__": {
                        **art_meta,
                        "factory_name": "WorkbenchCommandFactory",
                        "template_name": "Command",
                        "generated_fingerprint": f"ExpandedCommand_{pi}_{ci}",
                        "selector_values": {"slug": slug_val, "handler": handler},
                        "row_fields": [],
                        "hotswap": True,
                    },
                },
            )
            stacks.append(stack)
    return stacks


# ===================================================================
# 1. Factory expansion basics
# ===================================================================


class TestWorkbenchFactoryExpansion:
    """Verify expand_factory produces correct stacks, routes, and methods."""

    def test_expands_correct_stack_count(self):
        stacks = expand_factory(WorkbenchCommandFactory).stacks
        assert len(stacks) == PLUGIN_COUNT * COMMAND_COUNT

    def test_stack_names_and_table_names(self):
        stacks = expand_factory(WorkbenchCommandFactory).stacks
        names = {s.__name__ for s in stacks}
        expected_names = {
            f"Plugin{pi}Command{ci}Cmd" for pi in range(PLUGIN_COUNT) for ci in range(COMMAND_COUNT)
        }
        assert names == expected_names

        tablenames = {s.__tablename__ for s in stacks}
        expected_tables = {
            f"workbench_plugin_{pi}_cmd_{ci}_cmds"
            for pi in range(PLUGIN_COUNT)
            for ci in range(COMMAND_COUNT)
        }
        assert tablenames == expected_tables

    def test_route_count(self):
        stacks = expand_factory(WorkbenchCommandFactory).stacks
        total = sum(len(list(s.get_config().routes)) for s in stacks)
        assert total == PLUGIN_COUNT * COMMAND_COUNT

    def test_all_stacks_have_routes(self):
        stacks = expand_factory(WorkbenchCommandFactory).stacks
        for s in stacks:
            routes = list(s.get_config().routes)
            assert len(routes) == 1

    def test_generated_endpoint_method(self):
        stacks = expand_factory(WorkbenchCommandFactory).stacks
        for s in stacks:
            assert hasattr(s, "run")


# ===================================================================
# 2. Artefact metadata and selectors
# ===================================================================


class TestWorkbenchFactoryArtefactMetadata:
    """Verify artefact metadata, selectors, and hotswap flags."""

    def test_hotswap_metadata_present(self):
        stacks = expand_factory(WorkbenchCommandFactory).stacks
        for s in stacks:
            am = getattr(s, "__stackemic_artefact__", None)
            assert am is not None, f"{s.__name__} missing __stackemic_artefact__"
            assert am["hotswap"] is True

    def test_factory_name_and_template(self):
        stacks = expand_factory(WorkbenchCommandFactory).stacks
        for s in stacks:
            am = getattr(s, "__stackemic_artefact__", {})
            assert am.get("factory_name") == "WorkbenchCommandFactory"
            assert "Command" in am.get("template_name", "")

    def test_selector_values_present(self):
        stacks = expand_factory(WorkbenchCommandFactory).stacks
        for s in stacks:
            am = getattr(s, "__stackemic_artefact__", {})
            sv = am.get("selector_values", {})
            assert "slug" in sv
            assert "handler" in sv

    def test_generated_fingerprints_unique(self):
        stacks = expand_factory(WorkbenchCommandFactory).stacks
        fingerprints = {
            getattr(s, "__stackemic_artefact__", {}).get("generated_fingerprint") for s in stacks
        }
        assert len(fingerprints) == PLUGIN_COUNT * COMMAND_COUNT

    def test_env_values_match_selector_values(self):
        stacks = expand_factory(WorkbenchCommandFactory).stacks
        for s in stacks:
            am = getattr(s, "__stackemic_artefact__", {})
            sv = am.get("selector_values", {})
            fm = getattr(s, "__stackemic_factory__", {})
            env = fm.get("env", {})
            plugin_slug = env.get("plugin")
            command_slug = env.get("command")
            assert sv["slug"] == f"{plugin_slug}_{command_slug}"
            assert sv["handler"] in ("handler_a", "handler_b")


# ===================================================================
# 3. Artefact dispatch via Command.where(...).run(...)
# ===================================================================


class TestWorkbenchFactoryArtefactDispatch:
    """Verify Command.where(...).run(...) dispatch, errors, and edge cases."""

    def test_where_unique_slug_resolves(self):
        stacks = _build_mock_stacks()
        ctx = _make_context(app=SimpleNamespace(_stacks=stacks))
        set_current_endpoint_context(ctx)
        try:
            result = Command.where(slug="workbench_plugin_1_cmd_2").run(arguments={"key": "val"})
            assert result == {"plugin": 1, "command": 2, "args": {"key": "val"}}
        finally:
            clear_current_endpoint_context()

    def test_where_ambiguous_handler_raises(self):
        stacks = _build_mock_stacks()
        ctx = _make_context(app=SimpleNamespace(_stacks=stacks))
        set_current_endpoint_context(ctx)
        try:
            with pytest.raises(RuntimeError, match="found 6 generated artefact stacks"):
                Command.where(handler="handler_a").run(arguments={})
        finally:
            clear_current_endpoint_context()

    def test_where_no_match_raises(self):
        stacks = _build_mock_stacks()
        ctx = _make_context(app=SimpleNamespace(_stacks=stacks))
        set_current_endpoint_context(ctx)
        try:
            with pytest.raises(RuntimeError, match="no generated artefact stack matching"):
                Command.where(slug="nonexistent").run(arguments={})
        finally:
            clear_current_endpoint_context()

    def test_where_empty_stacks_raises(self):
        ctx = _make_context(app=SimpleNamespace(_stacks=[]))
        set_current_endpoint_context(ctx)
        try:
            with pytest.raises(RuntimeError, match="no expanded stacks"):
                Command.where(slug="test").run(arguments={})
        finally:
            clear_current_endpoint_context()

    def test_where_invalid_filter_raises(self):
        with pytest.raises(TypeError, match="not a field on"):
            Command.where(nonexistent_field="x")

    def test_where_no_active_context_raises(self):
        with pytest.raises(RuntimeError, match="active endpoint context"):
            Command.where(slug="test").run(arguments={})

    def test_where_no_method_raises(self):
        stacks = _build_mock_stacks()
        ctx = _make_context(app=SimpleNamespace(_stacks=stacks))
        set_current_endpoint_context(ctx)
        try:
            with pytest.raises(RuntimeError, match="no method"):
                Command.where(slug="workbench_plugin_0_cmd_0").nonexistent_method(arguments={})
        finally:
            clear_current_endpoint_context()


# ===================================================================
# 4. Stackemic initialization with factory
# ===================================================================


class TestWorkbenchFactoryStackemicInit:
    """Verify Stackemic(..., factories=[WorkbenchCommandFactory]) end to end."""

    def test_stackemic_accepts_factories_arg_and_generates_routes(self):
        api = Stackemic(
            "workbench-test",
            stacks=[],
            factories=[WorkbenchCommandFactory],
            database=SQLite(),
            mode="dev",
            schema_management={"mode": "bootstrap"},
        )
        generated = [r for r in api.config.routes if "Cmd" in r.owner]
        assert len(generated) == PLUGIN_COUNT * COMMAND_COUNT

    def test_factory_manifest_contains_all_artefacts(self):
        api = Stackemic(
            "workbench-manifest",
            stacks=[],
            factories=[WorkbenchCommandFactory],
            database=SQLite(),
            mode="dev",
            schema_management={"mode": "bootstrap"},
        )
        manifest = api._factory_manifest
        assert len(manifest) == 1
        entry = manifest[0]
        assert entry["factory"] == "WorkbenchCommandFactory"
        assert entry["tag"] == "workbench"
        assert entry["hotswap"] is True
        assert len(entry["artefacts"]) == PLUGIN_COUNT * COMMAND_COUNT
        selectors = [artefact["selectors"] for artefact in entry["artefacts"]]
        assert {selector["slug"] for selector in selectors} == {
            f"workbench_plugin_{pi}_cmd_{ci}"
            for pi in range(PLUGIN_COUNT)
            for ci in range(COMMAND_COUNT)
        }
        assert {selector["handler"] for selector in selectors} == {
            "handler_a",
            "handler_b",
        }

    def test_hotswap_registry_created(self):
        api = Stackemic(
            "workbench-hotswap",
            stacks=[],
            factories=[WorkbenchCommandFactory],
            database=SQLite(),
            mode="dev",
            schema_management={"mode": "bootstrap"},
        )
        assert hasattr(api, "_hotswap_registry")

    def test_tables_created_and_data_persisted(self):

        stacks = expand_factory(WorkbenchCommandFactory).stacks
        api = Stackemic(
            "workbench-persist",
            stacks=stacks,
            database=SQLite(),
            mode="dev",
            schema_management={"mode": "bootstrap"},
        )
        with LifespanTestClient(api.app):
            engine = api.database_runtime.engine
            table_names = sa_inspect(engine).get_table_names()

            expected_tables = {
                f"workbench_plugin_{pi}_cmd_{ci}_cmds"
                for pi in range(PLUGIN_COUNT)
                for ci in range(COMMAND_COUNT)
            }
            for t in expected_tables:
                assert t in table_names, f"Expected table '{t}' not found in {table_names}"

            # Persist a row via raw SQL
            tbl = "workbench_plugin_0_cmd_0_cmds"
            with engine.begin() as conn:
                conn.execute(
                    text(
                        f'INSERT INTO "{tbl}" '
                        "(id, slug, handler, created_at, updated_at) "
                        "VALUES (:i, :s, :h, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
                    ),
                    {"i": str(uuid.uuid4()), "s": "test_slug", "h": "handler_a"},
                )

            with engine.connect() as conn:
                rows = conn.execute(
                    text(f'SELECT slug, handler, created_at, updated_at FROM "{tbl}"')
                ).fetchall()
                assert len(rows) == 1
                assert rows[0][0] == "test_slug"
                assert rows[0][1] == "handler_a"
                assert rows[0][2] is not None
                assert rows[0][3] is not None

    def test_tables_created_via_explicit_development_bootstrap(self):

        stacks = expand_factory(WorkbenchCommandFactory).stacks
        api = Stackemic(
            "workbench-schema-init",
            stacks=stacks,
            database=SQLite(),
            mode="dev",
            schema_management={"mode": "bootstrap"},
        )
        with LifespanTestClient(api.app):
            engine = api.database_runtime.engine
            table_names = sa_inspect(engine).get_table_names()

            for pi in range(PLUGIN_COUNT):
                for ci in range(COMMAND_COUNT):
                    t = f"workbench_plugin_{pi}_cmd_{ci}_cmds"
                    assert t in table_names


# ===================================================================
# 5. Hotswap lifecycle — second init preserves rows
# ===================================================================


class TestWorkbenchFactoryHotswapLifecycle:
    """Verify second init preserves existing rows and refreshes last_seen."""

    def test_startup_upsert_preserves_artefacts(self, tmp_path):
        from sqlalchemy.orm import Session as SASession
        from stackemic.databases.migrations import (
            database_engine,
            migration_connection,
            upgrade_database,
        )
        from stackemic.runtime.serve.live.hotswaps import HotSwapRegistry
        from stackemic.runtime.services.schema_management.target import migration_target

        engine = database_engine(tmp_path / "hotswap.db")
        migration_app = SimpleNamespace(
            name="hotswap",
            project_root=tmp_path,
            database_url=f"sqlite:///{tmp_path / 'hotswap.db'}",
            _stacks=[],
            _plugin_manager=None,
            merged_applications=(),
        )
        with migration_connection(engine) as connection:
            upgrade_database(migration_target(migration_app), connection, app=migration_app)

        app = SimpleNamespace(_factory_manifest=[], session_factory=None)
        registry = HotSwapRegistry(app)
        app._hotswap_registry = registry
        app._factory_manifest = [
            {
                "factory": "WorkbenchCommandFactory",
                "tag": "workbench",
                "hotswap": True,
                "artefacts": [
                    {
                        "name": "Plugin0Command0Cmd",
                        "table_name": "workbench_plugin_0_cmd_0_cmds",
                        "selectors": {
                            "plugin": "workbench_plugin_0",
                            "command": "cmd_0",
                        },
                        "fingerprint": "Plugin0Command0Cmd",
                    },
                    {
                        "name": "Plugin1Command1Cmd",
                        "table_name": "workbench_plugin_1_cmd_1_cmds",
                        "selectors": {
                            "plugin": "workbench_plugin_1",
                            "command": "cmd_1",
                        },
                        "fingerprint": "Plugin1Command1Cmd",
                    },
                ],
            }
        ]

        count1 = registry.startup_upsert(engine=engine)
        assert count1 == 2

        with SASession(bind=engine) as db_session:
            with _Session.use(db_session):
                rows1 = registry.list()
        assert len(rows1) == 2

        first_seens = {}
        for row in rows1:
            first_seens[row["table_name"]] = row["first_seen"]

        count2 = registry.startup_upsert(engine=engine)
        assert count2 == 2

        with SASession(bind=engine) as db_session:
            with _Session.use(db_session):
                rows2 = registry.list()
        assert len(rows2) == 2

        for row in rows2:
            tname = row["table_name"]
            assert row["first_seen"] == first_seens[tname]
