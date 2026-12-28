# ruff: noqa: F821

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from typing import Literal

import pytest
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import create_engine
from stackemic import (
    GET,
    AccumulatorModel,
    Artefact,
    BaseModel,
    Constellation,
    Factory,
    Stack,
)
from stackemic.core.factories import expand_factory
from stackemic.core.schema import collect_persisted_models
from stackemic.databases.migrations import (
    MigrationTarget,
    application_metadata,
    migration_connection,
    model_differences,
)
from stackemic.runtime.boot.schema_startup import initialize_managed_schema_if_needed
from stackemic.runtime.services import schema_management as schema_management_module
from stackemic.runtime.services.schema_management import (
    SCHEMA_CODE_DATABASE_MISSING,
    SCHEMA_CODE_NOT_READY,
    SchemaManagementConfig,
    SchemaValidationError,
    enforce_schema_management_policy,
    resolve_schema_management_config,
)
from stackemic.runtime.services.schema_management.target import (
    collect_application_tables,
    migration_target,
)
from stackemic.vectors import Embed, Key, Vector, VectorModel

from ..integration._schema_instance import (
    application_instance,
    upgrade_instance,
    write_notes_revision,
)

_MODEL_COUNTER = 0


class _SchemaDocument(VectorModel):
    __tablename__ = "schema_document_template"

    vector_id: Key[str]
    vector: Vector[4]


class _SchemaDocuments(Factory):
    tag = "schema-documents"

    def load(self):
        return SimpleNamespace(items=(SimpleNamespace(key="a"), SimpleNamespace(key="b")))

    for item in data.items:

        class SchemaDocuments(Artefact(_SchemaDocument)):
            __name__ = f"SchemaDocuments{item.key}"
            __tablename__ = f"schema_documents_{item.key}"
            resource_key: str = f"{item.key}"


def _generated_vector_classes() -> list[type]:
    stacks = list(expand_factory(_SchemaDocuments).stacks)
    assert [stack.__tablename__ for stack in stacks] == ["schema_documents_a", "schema_documents_b"]
    return stacks


def _make_persisted_model(*, prefix: str = "SchemaModel") -> type[BaseModel]:
    global _MODEL_COUNTER
    _MODEL_COUNTER += 1
    name = f"{prefix}{_MODEL_COUNTER}"
    tablename = f"{prefix.lower()}_{_MODEL_COUNTER}"
    namespace = {
        "__tablename__": tablename,
        "__annotations__": {"id": int, "name": str},
        "name": "",
    }
    return type(name, (BaseModel,), namespace)


def _make_unmapped_base_model(*, prefix: str = "UnmappedSchemaModel") -> type[BaseModel]:
    global _MODEL_COUNTER
    _MODEL_COUNTER += 1
    name = f"{prefix}{_MODEL_COUNTER}"
    return type(name, (BaseModel,), {"__annotations__": {"id": int, "name": str}})


def _make_constellation(*, prefix: str = "SchemaComments") -> type[BaseModel]:
    """Authored constellation with an unresolved ``{primary_table}`` template."""

    global _MODEL_COUNTER
    _MODEL_COUNTER += 1
    name = f"{prefix}{_MODEL_COUNTER}"
    namespace = {
        "__tablename__": "{primary_table}_comments",
        "__annotations__": {"id": int, "task_id": int, "body": str},
        "task_id": 0,
        "body": "",
    }
    return type(name, (Constellation,), namespace)


def _make_stack_table(*composed: type, prefix: str = "StackTable") -> type:
    """A class over ``Stack(*composed)`` that declares its own table."""

    global _MODEL_COUNTER
    _MODEL_COUNTER += 1
    namespace = {
        "__tablename__": f"{prefix.lower()}_{_MODEL_COUNTER}",
        "__annotations__": {"name": str},
    }
    return type(f"{prefix}{_MODEL_COUNTER}", (Stack(*composed),), namespace)


def _write_unrelated_database(database: Path) -> None:
    """Create a SQLite file that holds one table no revision created."""

    with closing(sqlite3.connect(database)) as connection:
        connection.execute("CREATE TABLE unrelated (id INTEGER PRIMARY KEY)")
        connection.commit()


def _enforce(instance: object, *, models: list[type]) -> None:
    enforce_schema_management_policy(
        instance,
        target=migration_target(instance),
        models=models,
    )


def test_collect_persisted_models_keeps_only_mapped_models() -> None:
    persisted = _make_persisted_model(prefix="Persisted")
    unmapped = _make_unmapped_base_model(prefix="Unmapped")

    def ping(self) -> dict[str, bool]:
        return {"ok": True}

    RouteSurface = type(
        "RouteSurface",
        (Stack(BaseModel),),
        {"ping": GET("")(ping)},
    )

    assert collect_persisted_models([persisted, unmapped, RouteSurface]) == [persisted]


def test_collect_persisted_models_reads_models_from_stack_wrapper() -> None:
    first = _make_persisted_model(prefix="StackPersisted")
    second = _make_persisted_model(prefix="StackPersisted")

    assert collect_persisted_models([Stack(first, second)]) == [first, second]


def test_collect_persisted_models_prefers_mapped_single_base_stack_subclass() -> None:
    model = _make_persisted_model(prefix="SingleBase")

    assert collect_persisted_models([Stack(model)]) == [model]


def test_collect_persisted_models_includes_resolved_constellation_companions() -> None:
    primary = _make_persisted_model(prefix="ConstellationPrimary")
    comment = _make_constellation(prefix="FreshConstellationComments")

    assert collect_persisted_models([Stack(primary, comment)]) == [primary, comment]
    assert "{" not in comment.__tablename__
    assert hasattr(comment, "__table__")


def test_collect_persisted_models_includes_constellations_of_mixed_composition_once() -> None:
    task = _make_persisted_model(prefix="MixedConstellationTasks")
    project = _make_persisted_model(prefix="MixedConstellationProjects")
    comment = _make_constellation(prefix="MixedConstellationComments")
    stack = Stack(task, project, comment)

    assert collect_persisted_models([stack, stack]) == [task, project, comment]


def test_collect_persisted_models_skips_uncomposed_constellation_templates() -> None:
    primary = _make_persisted_model(prefix="UncomposedConstellationPrimary")
    orphan = _make_constellation(prefix="UncomposedConstellationComments")

    assert not hasattr(orphan, "__table__")
    assert collect_persisted_models([primary, orphan]) == [primary]


def test_runtime_schema_bootstrap_passes_constellations_to_schema_policy(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    primary = _make_persisted_model(prefix="DelegatedConstellationPrimary")
    comment = _make_constellation(prefix="DelegatedConstellationComments")
    calls: list[tuple[MigrationTarget, list[type[BaseModel]]]] = []

    def _record_policy(instance, *, target: MigrationTarget, models) -> None:
        calls.append((target, list(models)))

    monkeypatch.setattr(
        "stackemic.runtime.boot.schema_startup.enforce_schema_management_policy",
        _record_policy,
    )
    instance = application_instance(
        tmp_path,
        tmp_path / "runtime.sqlite3",
        _stacks=[Stack(primary, comment)],
        _hotswap_registry=None,
        database_runtime=SimpleNamespace(engine=create_engine("sqlite://")),
    )

    initialize_managed_schema_if_needed(instance)

    assert len(calls) == 1
    target, models = calls[0]
    assert target.project_root == tmp_path
    assert models == [primary.__table__, comment.__table__]


def test_collect_persisted_models_keeps_first_class_stack_tables() -> None:
    StackTable = type(
        "StackTable",
        (Stack(BaseModel),),
        {
            "__tablename__": "first_class_stack_tables",
            "__annotations__": {"name": str},
        },
    )

    assert collect_persisted_models([StackTable]) == [StackTable]


def test_collect_persisted_models_keeps_the_models_composed_onto_a_stack_table() -> None:
    first = _make_persisted_model(prefix="ComposedChild")
    second = _make_persisted_model(prefix="ComposedChild")
    parent = _make_stack_table(BaseModel, first, second)

    assert collect_persisted_models([parent]) == [parent, first, second]


def test_collect_persisted_models_lists_a_composed_and_registered_model_once() -> None:
    child = _make_persisted_model(prefix="RegisteredChild")
    parent = _make_stack_table(BaseModel, child)
    child_stack = type("RegisteredChildStack", (Stack(child),), {})

    assert collect_persisted_models([parent, child_stack]) == [parent, child]
    assert collect_persisted_models([child_stack, parent]) == [child, parent]


def test_collect_persisted_models_adds_no_table_for_a_vector_companion() -> None:
    class SchemaChunk(VectorModel):
        __tablename__ = "schema_chunks"

        text: Embed[Literal["semantic"]]
        vector: Vector[8]

    parent = _make_stack_table(BaseModel, SchemaChunk)

    assert collect_persisted_models([parent]) == [parent]


def test_collect_persisted_models_skips_generated_vector_classes() -> None:
    model = _make_persisted_model(prefix="BesideVectors")
    generated = _generated_vector_classes()

    assert collect_persisted_models(generated) == []
    assert collect_persisted_models([*generated, model]) == [model]


def test_collect_persisted_models_skips_a_named_stack_over_a_vector_model() -> None:
    assert collect_persisted_models([_make_stack_table(_SchemaDocument)]) == []


def test_collect_persisted_models_keeps_the_sql_models_composed_onto_a_vector_model() -> None:
    child = _make_persisted_model(prefix="VectorPrimaryChild")

    assert collect_persisted_models([_make_stack_table(_SchemaDocument, child)]) == [child]


def test_collect_persisted_models_keeps_a_stack_table_over_a_custom_base() -> None:
    base = _make_unmapped_base_model(prefix="CustomBase")
    child = _make_persisted_model(prefix="CustomBaseChild")
    alone = _make_stack_table(base)
    parent = _make_stack_table(base, child)

    assert collect_persisted_models([alone]) == [alone]
    assert collect_persisted_models([parent]) == [parent, child]


def test_collect_persisted_models_keeps_a_stack_table_over_an_accumulator_model() -> None:
    state = _make_stack_table(AccumulatorModel)

    assert collect_persisted_models([state]) == [state]


def test_collect_persisted_models_keeps_a_stack_table_over_mapped_models() -> None:
    first = _make_persisted_model(prefix="HybridPrimary")
    second = _make_persisted_model(prefix="HybridSecond")
    hybrid = _make_stack_table(first, second)

    assert collect_persisted_models([hybrid]) == [hybrid, first, second]


@pytest.mark.parametrize("custom_base", [False, True])
def test_autogenerate_proposes_no_change_for_the_tables_of_a_composed_stack(
    custom_base: bool,
) -> None:
    base = _make_unmapped_base_model(prefix="AutogenerateBase") if custom_base else BaseModel
    child = _make_persisted_model(prefix="AutogenerateChild")
    parent = _make_stack_table(base, child)
    tables = [parent.__table__, child.__table__]
    metadata = application_metadata(
        collect_application_tables(SimpleNamespace(_stacks=[parent])),
    )

    with create_engine("sqlite://").connect() as connection:
        for table in tables:
            table.create(connection)

        assert compare_metadata(MigrationContext.configure(connection), metadata) == []


def test_generated_vector_classes_add_no_difference_to_the_revisions(tmp_path: Path) -> None:
    instance = application_instance(
        tmp_path,
        tmp_path / "runtime.sqlite3",
        revisions=True,
        schema_management=SchemaManagementConfig(mode="bootstrap"),
    )
    upgrade_instance(instance)

    instance._stacks = _generated_vector_classes()

    with migration_connection(instance.database_runtime.engine) as connection:
        differences = model_differences(migration_target(instance), connection)

    # The instance has no model for the table of its revision, so only that difference remains.
    assert [(kind, table.name) for kind, table in differences] == [("remove_table", "notes")]


def test_runtime_schema_bootstrap_keeps_framework_tables_out_of_policy_models(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    model = _make_persisted_model(prefix="RuntimeHotswapSchema")
    calls: list[tuple[MigrationTarget, list[object]]] = []

    def _record_policy(instance, *, target, models) -> None:
        calls.append((target, list(models)))

    monkeypatch.setattr(
        "stackemic.runtime.boot.schema_startup.enforce_schema_management_policy",
        _record_policy,
    )
    upserts: list[object] = []
    registry = type(
        "Registry",
        (),
        {"startup_upsert": lambda self, *, engine: upserts.append(engine)},
    )()
    engine = create_engine("sqlite://")
    instance = application_instance(
        tmp_path,
        tmp_path / "runtime.sqlite3",
        _stacks=[model],
        _hotswap_registry=registry,
        database_runtime=SimpleNamespace(engine=engine),
    )

    initialize_managed_schema_if_needed(instance)

    ((target, models),) = calls
    assert models == [model.__table__]
    assert upserts == [engine]


def test_schema_management_verify_mode_raises_without_mutating_when_database_is_pending(
    tmp_path: Path,
) -> None:
    database = tmp_path / "runtime.sqlite3"
    _write_unrelated_database(database)
    write_notes_revision(tmp_path)
    before = database.read_bytes()
    instance = application_instance(
        tmp_path,
        database,
        revisions=True,
        mode="prod",
        schema_management=SchemaManagementConfig(mode="verify"),
    )
    with pytest.raises(SchemaValidationError) as exc_info:
        _enforce(instance, models=[])

    assert exc_info.value.code == SCHEMA_CODE_NOT_READY
    assert "stackemic migrate upgrade --app <module>:<attribute>" in str(exc_info.value)
    assert database.read_bytes() == before


def test_schema_management_verify_mode_reports_missing_database_file(tmp_path: Path) -> None:
    database = tmp_path / "absent.sqlite3"
    write_notes_revision(tmp_path)
    instance = application_instance(
        tmp_path,
        database,
        revisions=True,
        mode="prod",
        schema_management=SchemaManagementConfig(mode="verify"),
    )

    with pytest.raises(SchemaValidationError) as exc_info:
        _enforce(instance, models=[])

    assert exc_info.value.code == SCHEMA_CODE_DATABASE_MISSING
    assert not database.exists()


def test_schema_management_verify_mode_accepts_database_at_head(tmp_path: Path) -> None:
    database = tmp_path / "runtime.sqlite3"
    upgrade_instance(
        application_instance(
            tmp_path,
            database,
            revisions=True,
            schema_management=SchemaManagementConfig(mode="bootstrap"),
        )
    )
    instance = application_instance(
        tmp_path,
        database,
        revisions=True,
        mode="prod",
        schema_management=SchemaManagementConfig(mode="verify"),
    )

    _enforce(instance, models=[])


def test_schema_management_mapping_accepts_verify_mode() -> None:
    config = resolve_schema_management_config({"mode": "verify"})

    assert config == SchemaManagementConfig(mode="verify")


def test_schema_management_mapping_rejects_removed_validation_option() -> None:
    with pytest.raises(TypeError, match="unexpected schema_management option"):
        resolve_schema_management_config({"validation": "exact"})


def test_schema_management_server_logs_are_colorized_by_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.delenv("STACKEMIC_LOG_STYLE", raising=False)
    message = schema_management_module.render_schema_management_server_log(
        route="schema.startup",
        status="blocked",
        reason="schema_not_ready",
        project_key="runtime-key",
        db_url="sqlite:///runtime.db",
        commands=(
            "stackemic migrate plan --project-key runtime-key "
            "--application app --database runtime.db",
        ),
    )

    assert "\x1b[" in message
    assert "STACKEMIC DB MANAGEMENT" in message


def test_schema_management_server_logs_honor_no_color(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("NO_COLOR", "1")
    message = schema_management_module.render_schema_management_server_log(
        route="schema.startup",
        status="blocked",
        reason="schema_not_ready",
        project_key="runtime-key",
        db_url="sqlite:///runtime.db",
        commands=(
            "stackemic migrate plan --project-key runtime-key "
            "--application app --database runtime.db",
        ),
    )

    assert "\x1b[" not in message


@pytest.mark.parametrize("legacy_mode", ["create_missing", "manual", "migrations"])
def test_legacy_schema_management_modes_are_rejected(legacy_mode: str) -> None:
    with pytest.raises(
        ValueError,
        match="schema_management.mode must be one of: bootstrap, verify",
    ):
        SchemaManagementConfig(mode=legacy_mode)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("runtime_mode", "expected"), [("dev", "bootstrap"), ("prod", "verify"), (None, "verify")]
)
def test_schema_management_default_follows_the_runtime_mode(
    runtime_mode: str | None, expected: str
) -> None:
    from stackemic.runtime.services.schema_management import resolve_schema_management_config

    assert resolve_schema_management_config(None, runtime_mode=runtime_mode).mode == expected


def test_schema_management_bootstrap_is_refused_in_production() -> None:
    from stackemic.runtime.services.schema_management import (
        SchemaManagementConfig,
        resolve_schema_management_config,
    )

    for value in (SchemaManagementConfig(mode="bootstrap"), {"mode": "bootstrap"}):
        with pytest.raises(ValueError, match="forbidden in production"):
            resolve_schema_management_config(value, runtime_mode="prod")


def test_schema_management_mode_is_normalized_and_checked() -> None:
    from stackemic.runtime.services.schema_management import (
        SchemaManagementConfig,
        resolve_schema_management_config,
    )

    assert SchemaManagementConfig(mode=" Verify ").mode == "verify"  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="bootstrap, verify"):
        SchemaManagementConfig(mode="upgrade")  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="mapping"):
        resolve_schema_management_config("verify")  # type: ignore[arg-type]
