from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest

pytest.importorskip("cryptography")

from sqlalchemy import inspect, text
from stackemic import BaseModel, SchemaManagementConfig, Stackemic
from stackemic.access import Access
from stackemic.databases import SQLite
from stackemic.databases.migrations import create_revision
from stackemic.mesh import NetworkConfigError
from stackemic.runtime.boot.schema_startup import initialize_managed_schema_if_needed
from stackemic.runtime.services.schema_management.errors import SchemaValidationError
from stackemic.runtime.services.schema_management.target import migration_target
from stackemic.tooling.testing import write_initial_revision

from ._network_helpers import (
    NetNoteStack,
    make_app,
    make_network,
    new_network_seed,
    provision,
    start_node,
    stop_node,
)
from ._schema_instance import write_notes_revision


def test_network_none_keeps_instance_network_none(tmp_path: Path) -> None:
    assert make_app(tmp_path, "plain", network=None).network is None


def test_non_network_value_raises(tmp_path: Path) -> None:
    with pytest.raises(NetworkConfigError):
        make_app(tmp_path, "bad", network=object())  # type: ignore[arg-type]


def test_in_memory_sqlite_raises(tmp_path: Path) -> None:
    with pytest.raises(NetworkConfigError, match="file-backed SQLite"):
        Stackemic(
            "memory",
            database=SQLite(":memory:"),
            network=make_network(),
            mode="dev",
            project_root=tmp_path,
            access=Access(permissions=("client", "runner")),
        )


@pytest.mark.skipif(os.name == "nt", reason="POSIX modes")
def test_key_directory_and_node_key_are_private_and_reused(tmp_path: Path) -> None:
    app = make_app(tmp_path, "node", network=make_network())
    key_dir = tmp_path / "node.db.network"
    assert app.network.key_dir == key_dir
    assert stat.S_IMODE(key_dir.stat().st_mode) == 0o700
    assert stat.S_IMODE((key_dir / "node.key").stat().st_mode) == 0o600
    again = make_app(tmp_path, "node", network=make_network())
    assert again.network.node_id == app.network.node_id
    assert len(app.network.node_id) == 64


def test_blob_directory_defaults_next_to_the_database_and_is_not_created_at_boot(
    tmp_path: Path,
) -> None:
    app = make_app(tmp_path, "node", network=make_network())
    assert app.network.blob_dir == tmp_path / "node.db.blobs"
    assert not app.network.blob_dir.exists()


def test_network_directories_follow_a_percent_encoded_database_name_as_written(
    tmp_path: Path,
) -> None:
    app = Stackemic(
        "encoded",
        stacks=[NetNoteStack],
        database=SQLite(db_url=f"sqlite:///{tmp_path}/my%20node.db"),
        network=make_network(),
        mode="dev",
        schema_management=SchemaManagementConfig(mode="bootstrap"),
        project_root=tmp_path,
        access=Access(permissions=("client", "runner")),
    )
    assert app.network.key_dir == tmp_path / "my%20node.db.network"
    assert app.network.blob_dir == tmp_path / "my%20node.db.blobs"
    assert not (tmp_path / "my node.db").exists()
    assert not (tmp_path / "my node.db.network").exists()


def test_custom_blob_directory(tmp_path: Path) -> None:
    app = make_app(tmp_path, "node", network=make_network(blob_dir=tmp_path / "custom"))
    assert app.network.blob_dir == tmp_path / "custom"


@pytest.mark.skipif(os.name == "nt", reason="POSIX modes")
async def test_start_creates_a_private_blob_directory(tmp_path: Path) -> None:
    app = make_app(tmp_path, "node", network=make_network())
    provision(app, new_network_seed())
    await start_node(app)
    try:
        assert stat.S_IMODE(app.network.blob_dir.stat().st_mode) == 0o700
    finally:
        await stop_node(app)


def test_custom_key_dir(tmp_path: Path) -> None:
    app = make_app(tmp_path, "node", network=make_network(key_dir=tmp_path / "keys"))
    assert (tmp_path / "keys" / "node.key").is_file()
    assert app.network.key_dir == tmp_path / "keys"


def test_bootstrap_creates_network_schema_through_alembic(tmp_path: Path) -> None:
    app = make_app(tmp_path, "node", network=make_network())
    initialize_managed_schema_if_needed(app)
    engine = app.database_runtime.engine
    assert "_stackemic_network_nodes" in inspect(engine).get_table_names()
    with engine.connect() as connection:
        assert (
            connection.execute(text("SELECT node_id FROM _stackemic_network_state")).scalar_one()
            == app.network.node_id
        )
        versions = set(
            connection.execute(text("SELECT version_num FROM alembic_version")).scalars()
        )
        assert {"mesh_0006"} <= versions
        assert "_stackemic_network_schema" not in inspect(engine).get_table_names()
    engine.dispose()


def test_verify_mode_fails_closed_on_absent_database(tmp_path: Path) -> None:
    app = make_app(tmp_path, "node", network=make_network(), schema="verify")
    write_initial_revision(app)
    with pytest.raises(SchemaValidationError) as raised:
        initialize_managed_schema_if_needed(app)
    assert raised.value.code == "database_missing"
    app.database_runtime.engine.dispose()


def test_verify_mode_refuses_a_database_without_the_network_revision(tmp_path: Path) -> None:
    write_notes_revision(tmp_path)
    boot = make_app(tmp_path, "node", network=make_network())
    create_revision(migration_target(boot), app=boot, message="network notes")
    initialize_managed_schema_if_needed(boot)
    boot.database_runtime.engine.dispose()
    app = make_app(tmp_path, "node", network=make_network(), schema="verify")
    try:
        initialize_managed_schema_if_needed(app)
        with app.database_runtime.engine.begin() as connection:
            connection.execute(text("DELETE FROM alembic_version WHERE version_num = 'mesh_0006'"))
        with pytest.raises(SchemaValidationError, match="mesh_0006") as raised:
            initialize_managed_schema_if_needed(app)
        assert raised.value.code == "schema_not_ready"
    finally:
        app.database_runtime.engine.dispose()


def test_replication_plan_is_built_at_boot(tmp_path: Path) -> None:
    from ._network_helpers import NetNote  # noqa: F401  (model backing the default stack)

    app = make_app(tmp_path, "planned", network=make_network(scopes={NetNote: "owner"}))
    plan = app.network.replication_plan
    assert plan.get("net_notes").policy == "owner"
    assert plan.get("_stackemic_network_revocations") is not None
    MissingNote = type(
        "MissingNote", (BaseModel,), {"__tablename__": "missing", "__annotations__": {}}
    )
    with pytest.raises(NetworkConfigError, match="not a mounted model"):
        make_app(tmp_path, "bad-plan", network=make_network(scopes={MissingNote: "owner"}))
