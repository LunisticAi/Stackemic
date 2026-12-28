"""Tests for hotswap table metadata registry and endpoint context API."""

import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session as SASession
from stackemic.core.context.endpoint import EndpointContext
from stackemic.core.contracts.config import ModelSpec
from stackemic.databases.migrations import (
    migration_connection,
    upgrade_database,
)
from stackemic.runtime.serve.live.hotswaps import (
    HotSwapRegistry,
    _hotswap_metadata_table,
    wire_hotswap_registry,
)
from stackemic.runtime.services.schema_management.target import migration_target


def _create_metadata_table(engine) -> None:
    _hotswap_metadata_table().create(engine, checkfirst=True)


def _upgrade_hotswap_branch(engine) -> None:
    app = SimpleNamespace(
        name="hotswap",
        project_root=Path("."),
        database_url="sqlite://",
        _stacks=[],
        _plugin_manager=None,
        merged_applications=(),
    )
    with migration_connection(engine) as connection:
        upgrade_database(migration_target(app), connection, app=app)


class TestModelSpecHotswap:
    def test_model_spec_hotswap_default_false(self):
        spec = ModelSpec(name="Test", tablename="tests")
        assert spec.hotswap is False
        result = spec.to_dict()
        assert "hotswap" not in result

    def test_model_spec_hotswap_true_in_to_dict(self):
        spec = ModelSpec(name="Test", tablename="tests", hotswap=True)
        assert spec.hotswap is True
        result = spec.to_dict()
        assert result.get("hotswap") is True

    def test_to_dict_omits_hotswap_when_false(self):
        spec = ModelSpec(name="Test", tablename="tests", hotswap=False)
        result = spec.to_dict()
        assert "hotswap" not in result


class TestHotswapMetadataTable:
    def test_table_has_required_columns(self):
        table = _hotswap_metadata_table()
        assert table.name == "_stackemic_hotswap_metadata"
        assert "table_name" in table.c
        assert "factory_name" in table.c
        assert "artefact_name" in table.c
        assert "selectors" in table.c
        assert "fingerprint" in table.c
        assert "state" in table.c
        assert "source_kind" in table.c
        assert table.c.source_kind.nullable is False
        assert "first_seen" in table.c
        assert "last_seen" in table.c
        assert "cleanup_after_days" in table.c
        assert "dependencies" in table.c
        assert table.c.table_name.primary_key

    def test_hotswap_branch_creates_the_table(self):
        engine = create_engine("sqlite:///:memory:")
        _upgrade_hotswap_branch(engine)
        assert engine.dialect.has_table(engine.connect(), "_stackemic_hotswap_metadata")

    def test_hotswap_branch_is_idempotent(self):
        engine = create_engine("sqlite:///:memory:")
        _upgrade_hotswap_branch(engine)
        _upgrade_hotswap_branch(engine)  # should not raise
        assert engine.dialect.has_table(engine.connect(), "_stackemic_hotswap_metadata")


class TestHotSwapRegistryBasic:
    @pytest.fixture
    def engine(self):
        return create_engine("sqlite:///:memory:")

    @pytest.fixture
    def registry(self, engine):
        app = MagicMock()
        app._factory_manifest = []
        _create_metadata_table(engine)
        reg = HotSwapRegistry(app)
        return reg, engine

    @pytest.fixture
    def populated_registry(self, engine):
        app = MagicMock()
        app._factory_manifest = []
        _create_metadata_table(engine)
        reg = HotSwapRegistry(app)
        from sqlalchemy import insert

        now = datetime.now(timezone.utc)
        table = _hotswap_metadata_table()
        with engine.connect() as conn:
            conn.execute(
                insert(table).values(
                    table_name="products_us",
                    factory_name="WorkbenchFactory",
                    artefact_name="ProductsUS",
                    selectors={"region": "us"},
                    fingerprint="products_us_v1",
                    state="active",
                    first_seen=now,
                    last_seen=now,
                    cleanup_after_days=30,
                    dependencies={},
                    source_kind="template",
                )
            )
            conn.execute(
                insert(table).values(
                    table_name="products_eu",
                    factory_name="WorkbenchFactory",
                    artefact_name="ProductsEU",
                    selectors={"region": "eu"},
                    fingerprint="products_eu_v1",
                    state="active",
                    first_seen=now,
                    last_seen=now,
                    cleanup_after_days=30,
                    dependencies={},
                    source_kind="template",
                )
            )
            conn.execute(
                insert(table).values(
                    table_name="products_retired",
                    factory_name="WorkbenchFactory",
                    artefact_name="ProductsRetired",
                    selectors={},
                    fingerprint="retired_v1",
                    state="retired",
                    first_seen=now - timedelta(days=60),
                    last_seen=now - timedelta(days=60),
                    cleanup_after_days=30,
                    dependencies={},
                    source_kind="template",
                )
            )
            conn.commit()
        return reg, engine

    def test_list_empty(self, registry):
        reg, engine = registry
        from stackemic.core.session import Session as _SessionProxy

        with SASession(bind=engine) as db_session:
            with _SessionProxy.use(db_session):
                result = reg.list()
        assert result == []

    def test_list_populated(self, populated_registry):
        reg, engine = populated_registry
        from stackemic.core.session import Session as _SessionProxy

        with SASession(bind=engine) as db_session:
            with _SessionProxy.use(db_session):
                result = reg.list()
        assert len(result) == 3

    def test_find_by_factory_name(self, populated_registry):
        reg, engine = populated_registry
        from stackemic.core.session import Session as _SessionProxy

        with SASession(bind=engine) as db_session:
            with _SessionProxy.use(db_session):
                result = reg.find(factory_name="WorkbenchFactory")
        assert len(result) == 3

    def test_find_by_state(self, populated_registry):
        reg, engine = populated_registry
        from stackemic.core.session import Session as _SessionProxy

        with SASession(bind=engine) as db_session:
            with _SessionProxy.use(db_session):
                result = reg.find(state="retired")
        assert len(result) == 1
        assert result[0]["table_name"] == "products_retired"

    def test_find_by_table_name(self, populated_registry):
        reg, engine = populated_registry
        from stackemic.core.session import Session as _SessionProxy

        with SASession(bind=engine) as db_session:
            with _SessionProxy.use(db_session):
                result = reg.find(table_name="products_us")
        assert len(result) == 1
        assert result[0]["fingerprint"] == "products_us_v1"

    def test_delete_removes_metadata(self, populated_registry):
        reg, engine = populated_registry
        from sqlalchemy import Column, Integer, String, Table
        from sqlalchemy import MetaData as SAMetaData
        from stackemic.core.session import Session as _SessionProxy

        md = SAMetaData()
        Table(
            "products_us",
            md,
            Column("id", Integer, primary_key=True),
            Column("name", String(50)),
        )
        md.create_all(engine)

        db_session = SASession(bind=engine, autoflush=False)
        try:
            with _SessionProxy.use(db_session):
                reg.delete("products_us")
                db_session.commit()
        finally:
            db_session.close()

        db_session2 = SASession(bind=engine)
        try:
            with _SessionProxy.use(db_session2):
                remaining = reg.list()
            assert len(remaining) == 2
        finally:
            db_session2.close()

    def test_delete_raises_on_dependency(self, populated_registry):
        reg, engine = populated_registry
        from sqlalchemy import update
        from stackemic.core.session import Session as _SessionProxy

        table = _hotswap_metadata_table()
        with engine.connect() as conn:
            conn.execute(
                update(table)
                .where(table.c.table_name == "products_eu")
                .values(dependencies={"depends_on": "products_us"})
            )
            conn.commit()

        with SASession(bind=engine) as db_session:
            with _SessionProxy.use(db_session):
                with pytest.raises(RuntimeError, match="depend on it"):
                    reg.delete("products_us")

    def test_cleanup_expired(self, populated_registry):
        reg, engine = populated_registry
        from stackemic.core.session import Session as _SessionProxy

        with SASession(bind=engine) as db_session:
            with _SessionProxy.use(db_session):
                count = reg.cleanup_expired()
        assert count == 1

    def test_import_factory(self):
        app = MagicMock()
        app.session_factory = None
        app._factory_manifest = [
            {
                "factory": "WorkbenchFactory",
                "tag": "workbench",
                "hotswap": True,
                "artefacts": [
                    {
                        "name": "ProductsUS",
                        "table_name": "workbench_products_us",
                        "selectors": {"region": "us"},
                        "fingerprint": "workbench_products_us",
                    },
                    {
                        "name": "ProductsEU",
                        "table_name": "workbench_products_eu",
                        "selectors": {"region": "eu"},
                        "fingerprint": "workbench_products_eu",
                    },
                ],
            }
        ]

        engine = create_engine("sqlite:///:memory:")
        _create_metadata_table(engine)
        reg = HotSwapRegistry(app)
        from stackemic.core.session import Session as _SessionProxy

        db_session = SASession(bind=engine)
        try:
            with _SessionProxy.use(db_session):
                count = reg.import_factory("WorkbenchFactory")
            db_session.commit()
        finally:
            db_session.close()
        assert count == 2

        db_session2 = SASession(bind=engine)
        try:
            with _SessionProxy.use(db_session2):
                result = reg.list()
            assert len(result) == 2
        finally:
            db_session2.close()

    def test_import_factory_non_hotswap_raises(self):
        app = MagicMock()
        app._factory_manifest = [
            {
                "factory": "RegularFactory",
                "tag": None,
                "hotswap": False,
                "artefacts": [],
            }
        ]
        reg = HotSwapRegistry(app)
        with pytest.raises(ValueError, match="not a hotswap factory"):
            reg.import_factory("RegularFactory")

    def test_import_factory_not_found_raises(self):
        app = MagicMock()
        app._factory_manifest = []
        reg = HotSwapRegistry(app)
        with pytest.raises(ValueError, match="No factory named"):
            reg.import_factory("UnknownFactory")

    def test_startup_upsert(self):
        app = MagicMock()
        app.session_factory = None
        app._factory_manifest = [
            {
                "factory": "WorkbenchFactory",
                "tag": "workbench",
                "hotswap": True,
                "artefacts": [
                    {
                        "name": "ProductsUS",
                        "table_name": "workbench_products_us",
                        "selectors": {"region": "us"},
                        "fingerprint": "workbench_products_us",
                    },
                ],
            },
            {
                "factory": "RegularFactory",
                "tag": None,
                "hotswap": False,
                "artefacts": [
                    {
                        "name": "NormalProduct",
                        "table_name": "normal_products",
                        "selectors": {},
                        "fingerprint": "normal_products",
                    },
                ],
            },
        ]

        engine = create_engine("sqlite:///:memory:")
        _create_metadata_table(engine)
        reg = HotSwapRegistry(app)

        count = reg.startup_upsert(engine=engine)
        assert count == 1

        from stackemic.core.session import Session as _SessionProxy

        with SASession(bind=engine) as db_session:
            with _SessionProxy.use(db_session):
                result = reg.list()
        assert len(result) == 1
        assert result[0]["table_name"] == "workbench_products_us"
        assert result[0]["state"] == "active"

    def test_startup_upsert_refreshes_last_seen(self):
        app = MagicMock()
        app.session_factory = None
        app._factory_manifest = [
            {
                "factory": "WorkbenchFactory",
                "tag": "workbench",
                "hotswap": True,
                "artefacts": [
                    {
                        "name": "ProductsUS",
                        "table_name": "workbench_products_us",
                        "selectors": {"region": "us"},
                        "fingerprint": "workbench_products_us_v1",
                    },
                ],
            },
        ]

        engine = create_engine("sqlite:///:memory:")
        _create_metadata_table(engine)
        old_now = datetime.now(timezone.utc) - timedelta(days=10)

        from sqlalchemy import insert

        table = _hotswap_metadata_table()
        with engine.connect() as conn:
            conn.execute(
                insert(table).values(
                    table_name="workbench_products_us",
                    factory_name="WorkbenchFactory",
                    artefact_name="ProductsUS",
                    selectors={"region": "us"},
                    fingerprint="workbench_products_us_v1",
                    state="active",
                    first_seen=old_now,
                    last_seen=old_now,
                    cleanup_after_days=30,
                    dependencies={},
                    source_kind="template",
                )
            )
            conn.commit()

        reg = HotSwapRegistry(app)
        reg.startup_upsert(engine=engine)

        from stackemic.core.session import Session as _SessionProxy

        with SASession(bind=engine) as db_session:
            with _SessionProxy.use(db_session):
                records = reg.find(table_name="workbench_products_us")
        assert len(records) == 1
        assert records[0]["fingerprint"] == "workbench_products_us_v1"
        assert records[0]["state"] == "active"
        assert records[0]["last_seen"] > old_now.isoformat()

    def test_startup_upsert_rejects_fingerprint_mismatch(self):
        app = MagicMock()
        app.session_factory = None
        app._factory_manifest = [
            {
                "factory": "WorkbenchFactory",
                "tag": "workbench",
                "hotswap": True,
                "artefacts": [
                    {
                        "name": "ProductsUS",
                        "table_name": "workbench_products_us",
                        "selectors": {"region": "us"},
                        "fingerprint": "workbench_products_us_v2",
                    },
                ],
            },
        ]

        engine = create_engine("sqlite:///:memory:")
        _create_metadata_table(engine)
        from sqlalchemy import insert

        table = _hotswap_metadata_table()
        now = datetime.now(timezone.utc)
        with engine.connect() as conn:
            conn.execute(
                insert(table).values(
                    table_name="workbench_products_us",
                    factory_name="WorkbenchFactory",
                    artefact_name="ProductsUS",
                    selectors={"region": "us"},
                    fingerprint="workbench_products_us_v1",
                    state="retired",
                    first_seen=now,
                    last_seen=now,
                    cleanup_after_days=30,
                    dependencies={},
                    source_kind="template",
                )
            )
            conn.commit()

        reg = HotSwapRegistry(app)
        with pytest.raises(RuntimeError, match="fingerprint changed"):
            reg.startup_upsert(engine=engine)

    def test_startup_upsert_updates_dynamic_fingerprint_change(self, caplog):
        app = MagicMock()
        app.session_factory = None
        app._factory_manifest = [
            {
                "factory": "WorkbenchFactory",
                "tag": "workbench",
                "hotswap": True,
                "artefacts": [
                    {
                        "name": "ProductsUS",
                        "table_name": "workbench_products_us",
                        "selectors": {"region": "us", "shard": "v2"},
                        "fingerprint": "workbench_products_us_v2",
                        "source": {"kind": "dynamic"},
                    },
                ],
            },
        ]

        engine = create_engine("sqlite:///:memory:")
        _create_metadata_table(engine)
        from sqlalchemy import insert

        table = _hotswap_metadata_table()
        old_now = datetime.now(timezone.utc) - timedelta(days=10)
        with engine.connect() as conn:
            conn.execute(
                insert(table).values(
                    table_name="workbench_products_us",
                    factory_name="WorkbenchFactory",
                    artefact_name="ProductsUS",
                    selectors={"region": "us", "shard": "v1"},
                    fingerprint="workbench_products_us_v1",
                    state="active",
                    first_seen=old_now,
                    last_seen=old_now,
                    cleanup_after_days=30,
                    dependencies={},
                    source_kind="dynamic",
                )
            )
            conn.commit()

        reg = HotSwapRegistry(app)
        with caplog.at_level(logging.INFO):
            reg.startup_upsert(engine=engine)

        from stackemic.core.session import Session as _SessionProxy

        with SASession(bind=engine) as db_session:
            with _SessionProxy.use(db_session):
                records = reg.find(table_name="workbench_products_us")
        assert len(records) == 1
        assert records[0]["fingerprint"] == "workbench_products_us_v2"
        assert records[0]["selectors"] == {"region": "us", "shard": "v2"}
        assert records[0]["source_kind"] == "dynamic"
        assert records[0]["last_seen"] > old_now.isoformat()
        assert "external stack changed; metadata updated" in caplog.text

    def test_startup_upsert_retires_missing_artefacts(self):
        app = MagicMock()
        app.session_factory = None
        app._factory_manifest = [
            {
                "factory": "WorkbenchFactory",
                "tag": "workbench",
                "hotswap": True,
                "artefacts": [
                    {
                        "name": "ProductsEU",
                        "table_name": "workbench_products_eu",
                        "selectors": {"region": "eu"},
                        "fingerprint": "workbench_products_eu",
                    },
                ],
            },
        ]

        engine = create_engine("sqlite:///:memory:")
        _create_metadata_table(engine)
        from sqlalchemy import insert

        table = _hotswap_metadata_table()
        now = datetime.now(timezone.utc)
        with engine.connect() as conn:
            conn.execute(
                insert(table).values(
                    table_name="workbench_products_us",
                    factory_name="WorkbenchFactory",
                    artefact_name="ProductsUS",
                    selectors={"region": "us"},
                    fingerprint="workbench_products_us",
                    state="active",
                    first_seen=now,
                    last_seen=now,
                    cleanup_after_days=30,
                    dependencies={},
                    source_kind="template",
                )
            )
            conn.commit()

        reg = HotSwapRegistry(app)
        reg.startup_upsert(engine=engine)

        from stackemic.core.session import Session as _SessionProxy

        with SASession(bind=engine) as db_session:
            with _SessionProxy.use(db_session):
                retired = reg.find(table_name="workbench_products_us")
                active = reg.find(table_name="workbench_products_eu")
        assert retired[0]["state"] == "retired"
        assert active[0]["state"] == "active"


class TestWireHotswap:
    def test_wire_hotswap_registry(self):
        instance = MagicMock()
        wire_hotswap_registry(instance)
        assert hasattr(instance, "_hotswap_registry")
        assert isinstance(instance._hotswap_registry, HotSwapRegistry)

    def test_endpoint_context_hotswap_access(self):
        app = MagicMock()
        registry = MagicMock()
        app._hotswap_registry = registry

        ctx = EndpointContext(
            app=app,
            request=None,
            route_spec=MagicMock(),
        )
        assert ctx.hotswaps is registry

    def test_endpoint_context_hotswap_no_registry_raises(self):
        app = MagicMock()
        del app._hotswap_registry

        ctx = EndpointContext(
            app=app,
            request=None,
            route_spec=MagicMock(),
        )
        with pytest.raises(RuntimeError, match="No hotswap registry"):
            ctx.hotswaps
