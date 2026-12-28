from __future__ import annotations

from types import SimpleNamespace

import pytest

pytest.importorskip("cryptography")

from sqlalchemy import Column, Integer, MetaData, String, Table
from stackemic import BaseModel, Stack
from stackemic.core.stacks.hybrid import merge_configs
from stackemic.files import Files
from stackemic.files.api import FilesAPI
from stackemic.mesh import LocalNetwork, LocalTransport, Network, NetworkConfigError
from stackemic.plugins.sdk import PluginTable
from stackemic.runtime.boot.app.network_scopes import bind_network_scopes
from stackemic.runtime.network.replication import build_replication_plan, table_fingerprint
from stackemic.vectors.model import Key, Vector, VectorModel


class PlanNoteModel(BaseModel):
    __tablename__ = "plan_notes"

    title: str


class PlanNote(Stack(PlanNoteModel)):
    pass


class IntegerKeyNote(Stack(BaseModel)):
    __tablename__ = "plan_integer_notes"
    id: int

    title: str


class PlanDoc(VectorModel):
    __tablename__ = "plan_docs"

    id: Key[str]
    vector: Vector[2]


class NetworkPlanDoc(VectorModel):
    __tablename__ = "plan_network_docs"
    __network__ = "multi_writer"

    id: Key[str]
    vector: Vector[2]


class FrameworkTable:
    __tablename__ = "_stackemic_jobs"


def network(**overrides) -> Network:
    return Network(transport=LocalTransport(LocalNetwork()), roles=("client",), **overrides)


def instance(*stacks, files=None, plugin_tables=(), **network_options) -> SimpleNamespace:
    """An application stand-in whose graph carries the resolved scopes."""

    app = SimpleNamespace(
        _stacks=list(stacks),
        config=merge_configs(*[stack.get_config() for stack in stacks]),
        network=SimpleNamespace(config=network(**network_options)),
        files=FilesAPI(files or Files(), {}),
        _plugin_manager=SimpleNamespace(
            plugin_tables=lambda: tuple(PluginTable(t, n) for t, n in plugin_tables)
        ),
    )
    bind_network_scopes(app)
    return app


def plan_of(*stacks, **options):
    return build_replication_plan(instance(*stacks, **options))


class OwnedNoteModel(BaseModel):
    __tablename__ = "plan_owned_notes"
    __network__ = "owner"

    title: str


class OwnedNote(Stack(OwnedNoteModel)):
    pass


class PlanDocStack(Stack(PlanDoc)):
    pass


class NetworkPlanDocStack(Stack(NetworkPlanDoc)):
    pass


def test_a_declared_scope_enters_the_plan_with_its_policy():
    plan = plan_of(OwnedNote)
    note = plan.get("plan_owned_notes")
    assert note.policy == "owner" and note.model is not None
    assert note.tenant_column is None and len(note.fingerprint) == 64
    revocations = plan.get("_stackemic_network_revocations")
    assert revocations.policy == "owner" and revocations.model is None
    assert plan


def test_the_mode_local_keeps_the_plan_to_the_framework_tables():
    plan = plan_of(PlanNote)
    assert not plan
    assert set(plan.tables) == {
        "_stackemic_network_revocations",
        "_stackemic_blob_holders",
        "_stackemic_leases",
    }


def test_an_override_beats_the_declaration():
    assert plan_of(OwnedNote, scopes={OwnedNoteModel: "local"}).get("plan_owned_notes") is None
    assert (
        plan_of(PlanNote, scopes={PlanNoteModel: "multi_writer"}).get("plan_notes").policy
        == "multi_writer"
    )


def test_the_mode_network_shares_every_undeclared_table():
    plan = plan_of(PlanNote, scope="network")
    assert plan.get("plan_notes").policy == "multi_writer"
    assert plan.get("_stackemic_files").policy == "multi_writer"


def test_every_plan_replicates_the_blob_holders_with_the_owner_policy():
    for plan in (plan_of(OwnedNote), plan_of(PlanNote)):
        holders = plan.get("_stackemic_blob_holders")
        assert holders.policy == "owner"
        assert holders.model is None and holders.tenant_column == "tenant"
        assert len(holders.fingerprint) == 64


def test_every_plan_replicates_the_lease_table_with_the_owner_policy():
    for plan in (plan_of(OwnedNote), plan_of(PlanNote), plan_of(PlanNote, scope="network")):
        leases = plan.get("_stackemic_leases")
        assert leases.policy == "owner"
        assert leases.model is None and leases.tenant_column is None
        assert len(leases.fingerprint) == 64


def test_the_file_index_is_replicated_only_when_a_file_scope_goes_to_peers():
    assert plan_of(PlanNote).get("_stackemic_files") is None
    plan = plan_of(PlanNote, files=Files(network={"data/shared": "multi_writer"}))
    files = plan.get("_stackemic_files")
    assert files.policy == "multi_writer"
    assert files.model is None and files.tenant_column == "tenant"
    assert len(files.fingerprint) == 64


def test_different_file_scopes_give_different_digests():
    first = plan_of(PlanNote, files=Files(network={"data/a": "multi_writer"}))
    second = plan_of(PlanNote, files=Files(network={"data/b": "multi_writer"}))
    assert first.digest != second.digest


def test_the_vector_table_is_replicated_only_for_a_network_index():
    local = plan_of(PlanDocStack)
    assert local.get("_stackemic_vectors") is None
    shared = plan_of(NetworkPlanDocStack)
    vectors = shared.get("_stackemic_vectors")
    assert vectors.policy == "multi_writer"
    assert vectors.model is None and vectors.tenant_column == "tenant"
    assert len(vectors.fingerprint) == 64
    assert shared.digest != local.digest
    assert shared.selection == ("data_permissions:admin", "vectors:plan_network_docs")
    assert plan_of(PlanDocStack, scopes={PlanDoc: "multi_writer"}).get("_stackemic_vectors")


def test_a_job_schedule_table_is_replicated_only_for_a_scheduled_network_job():
    from stackemic import Every, job

    class LocalTicks(Stack(BaseModel)):
        __tablename__ = "plan_local_ticks"

        @job(schedule=Every(60))
        async def tick(self) -> None: ...

    class NetworkTicks(Stack(BaseModel)):
        __tablename__ = "plan_network_ticks"

        @job(schedule=Every(60), queue="default")
        async def tick(self) -> None: ...

    assert plan_of(LocalTicks).get("_stackemic_job_schedules") is None
    assert plan_of(NetworkTicks).get("_stackemic_job_schedules").policy == "multi_writer"


def test_an_override_for_an_unmounted_model_is_rejected():
    with pytest.raises(NetworkConfigError, match="not a mounted model"):
        instance(PlanNote, scopes={IntegerKeyNote: "owner"})


def test_non_string_primary_key_rejected():
    with pytest.raises(NetworkConfigError, match="primary key"):
        plan_of(IntegerKeyNote, scopes={IntegerKeyNote: "owner"})
    with pytest.raises(NetworkConfigError, match="declare it local"):
        plan_of(IntegerKeyNote, scope="network")


def test_a_vector_index_cannot_use_the_owner_scope():
    with pytest.raises(NetworkConfigError, match="owner"):
        network(scopes={PlanDoc: "owner"})


def test_framework_table_name_rejected_by_config():
    with pytest.raises(NetworkConfigError):
        network(scopes={FrameworkTable: "owner"})


def test_fingerprint_changes_with_type_but_not_with_column_order():
    def make(*columns):
        return Table("t", MetaData(), *columns)

    base = make(Column("id", String(36), primary_key=True), Column("n", Integer))
    reordered = make(Column("n", Integer), Column("id", String(36), primary_key=True))
    retyped = make(Column("id", String(36), primary_key=True), Column("n", String(5)))
    assert table_fingerprint(base) == table_fingerprint(reordered)
    assert table_fingerprint(base) != table_fingerprint(retyped)


def test_tenant_column_detection():
    class TenantModel(BaseModel):
        __tablename__ = "plan_tenant_notes"
        __tenant_key__ = "tenant_id"

        title: str
        tenant_id: str

    plan = plan_of(Stack(TenantModel), scopes={TenantModel: "owner"})
    assert plan.get("plan_tenant_notes").tenant_column == "tenant_id"


def test_the_digest_is_computed_from_table_names_policies_and_fingerprints():
    import hashlib
    import json

    plan = plan_of(PlanNote, scopes={PlanNoteModel: "owner"})
    entries = sorted(
        [entry.name, entry.policy, entry.fingerprint] for entry in plan.tables.values()
    )
    encoded = json.dumps(
        {"tables": entries, "selection": list(plan.selection)},
        separators=(",", ":"),
        ensure_ascii=True,
    )
    assert plan.digest == hashlib.sha256(encoded.encode()).hexdigest()
    assert "plan_notes" in {entry[0] for entry in entries}


def test_plugin_tables_with_a_replicated_policy_enter_the_plan_as_framework_tables():
    shared = Table("plan_plugin_shared", MetaData(), Column("id", String(36), primary_key=True))
    private = Table("plan_plugin_private", MetaData(), Column("id", String(36), primary_key=True))
    plan = plan_of(plugin_tables=((shared, "multi_writer"), (private, "local")))
    entry = plan.get("plan_plugin_shared")
    assert entry.policy == "multi_writer" and entry.model is None and entry.tenant_column is None
    assert entry.table is shared and entry.fingerprint == table_fingerprint(shared)
    assert plan.get("plan_plugin_private") is None


def test_a_plugin_table_without_a_scope_follows_the_mode():
    table = Table("plan_plugin_default", MetaData(), Column("id", String(36), primary_key=True))
    assert plan_of(plugin_tables=((table, None),)).get("plan_plugin_default") is None
    shared = plan_of(plugin_tables=((table, None),), scope="network")
    assert shared.get("plan_plugin_default").policy == "multi_writer"


def test_a_replicated_plugin_table_needs_the_string_key_id():
    keyless = Table("plan_plugin_keyless", MetaData(), Column("key", String(36), primary_key=True))
    with pytest.raises(NetworkConfigError, match="'id'"):
        plan_of(plugin_tables=((keyless, "owner"),))


def test_a_plugin_table_cannot_reuse_a_replicated_table_name():
    clash = Table("plan_notes", MetaData(), Column("id", String(36), primary_key=True))
    with pytest.raises(NetworkConfigError, match="plan_notes"):
        plan_of(PlanNote, plugin_tables=((clash, "owner"),), scopes={PlanNoteModel: "multi_writer"})


def test_framework_tables_with_a_tenant_column_name_it():
    from stackemic.mesh.schema import BLOB_HOLDERS_TABLE, LEASES_TABLE, NETWORK_REVOCATIONS_TABLE
    from stackemic.runtime.network.replication.plan import COORDINATION_TABLES

    plan = plan_of(NetworkPlanDocStack, files=Files(network={"data/shared": "multi_writer"}))
    for name in ("_stackemic_files", "_stackemic_vectors", "_stackemic_blob_holders"):
        assert plan.get(name).tenant_column == "tenant"
    assert plan.get("_stackemic_leases").tenant_column is None
    assert COORDINATION_TABLES == {
        NETWORK_REVOCATIONS_TABLE.name,
        LEASES_TABLE.name,
        BLOB_HOLDERS_TABLE.name,
    }


def test_the_file_index_row_id_hashes_location_tenant_and_path():
    import hashlib

    from stackemic.files.api import file_row_id

    expected = hashlib.sha256(b"data\x00t1\x00reports/a.json").hexdigest()
    assert file_row_id("data", "t1", "reports/a.json") == expected
    assert file_row_id("data", None, "a") == hashlib.sha256(b"data\x00\x00a").hexdigest()
    assert file_row_id("data", None, "a") != file_row_id("roaming", None, "a")


def test_live_tables_name_the_tables_of_live_models():
    plan = plan_of(PlanNote, scopes={PlanNoteModel: "multi_writer"}, live=(PlanNoteModel,))
    assert plan.live_tables == frozenset({"plan_notes"})
    assert plan_of(PlanNote, scopes={PlanNoteModel: "multi_writer"}).live_tables == frozenset()


def test_a_live_model_without_a_network_scope_is_refused():
    with pytest.raises(NetworkConfigError, match="has no network scope"):
        plan_of(PlanNote, live=(PlanNoteModel,))


def test_the_live_set_does_not_change_the_digest():
    scopes = {PlanNoteModel: "multi_writer"}
    assert (
        plan_of(PlanNote, scopes=scopes, live=(PlanNoteModel,)).digest
        == plan_of(PlanNote, scopes=scopes).digest
    )


def test_an_admin_written_model_is_flagged_and_selected():
    scopes = {PlanNoteModel: "multi_writer"}
    plan = plan_of(PlanNote, scopes=scopes, admin_written=(PlanNoteModel,))
    assert plan.tables["plan_notes"].admin_written is True
    assert "admin_written:plan_notes" in plan.selection
    plain = plan_of(PlanNote, scopes=scopes)
    assert plain.tables["plan_notes"].admin_written is False
    assert plain.digest != plan.digest


def test_an_admin_written_model_without_scope_is_refused():
    with pytest.raises(NetworkConfigError, match="declare it owner or multi_writer"):
        plan_of(PlanNote, admin_written=(PlanNoteModel,))
