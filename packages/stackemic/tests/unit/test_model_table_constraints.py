from __future__ import annotations

import importlib

import pytest
from sqlalchemy import inspect
from sqlalchemy.exc import IntegrityError
from stackemic import BaseModel
from stackemic.schema import (
    CheckConstraint,
    Column,
    ForeignKey,
    ForeignKeyConstraint,
    PrimaryKeyConstraint,
    String,
    UniqueConstraint,
)
from stackemic.tooling.freeze.spec import build_model_entry
from stackemic.tooling.testing.helpers import testing_database_for


class ConstraintParent(BaseModel):
    __tablename__ = "constraint_parents"

    subject_key: str = Column(String(64), nullable=False)

    __constraints__ = [
        PrimaryKeyConstraint("id", name="pk_constraint_parents"),
        UniqueConstraint(
            "subject_key",
            name="uq_constraint_parents_subject_key",
        ),
    ]


class ConstraintChild(BaseModel):
    __tablename__ = "constraint_children"

    parent_id: str = Column(String(36), nullable=False)
    alias: str = Column(String(100), nullable=False)
    relation: str = Column(String(32), nullable=False)

    __constraints__ = [
        PrimaryKeyConstraint("id", name="pk_constraint_children"),
        UniqueConstraint(
            "parent_id",
            "alias",
            "relation",
            name="uq_constraint_children_identity",
        ),
        CheckConstraint(
            "length(alias) > 0",
            name="ck_constraint_children_alias_nonempty",
        ),
        ForeignKeyConstraint(
            ["parent_id"],
            ["constraint_parents.id"],
            name="fk_constraint_children_parent",
            ondelete="CASCADE",
        ),
    ]

    __indexes__ = [
        {
            "fields": ["relation", "alias"],
            "name": "ix_constraint_children_relation_alias",
            "unique": False,
        },
    ]


class CompositeConstraintParent(BaseModel):
    __tablename__ = "composite_constraint_parents"

    namespace: str = Column(String(64), primary_key=True)
    external_id: str = Column(String(64), primary_key=True)

    __constraints__ = [
        PrimaryKeyConstraint(
            "namespace",
            "external_id",
            name="pk_composite_constraint_parents",
        ),
    ]


class CompositeConstraintChild(BaseModel):
    __tablename__ = "composite_constraint_children"

    parent_namespace: str = Column(String(64), nullable=False)
    parent_external_id: str = Column(String(64), nullable=False)
    lookup_key: str = Column(String(64), nullable=False)

    __constraints__ = [
        ForeignKeyConstraint(
            ["parent_namespace", "parent_external_id"],
            [
                "composite_constraint_parents.namespace",
                "composite_constraint_parents.external_id",
            ],
            name="fk_composite_constraint_children_parent",
            onupdate="CASCADE",
        ),
    ]
    __indexes__ = [
        {
            "fields": ["parent_namespace", "lookup_key"],
            "name": "uq_composite_constraint_children_lookup",
            "unique": True,
        },
    ]


class ColumnConstraintChild(BaseModel):
    __tablename__ = "column_constraint_children"

    parent_id: str = Column(
        String(36),
        ForeignKey("constraint_parents.id", ondelete="CASCADE"),
        nullable=False,
    )
    external_key: str = Column(String(64), nullable=False, unique=True)


def test_constraints_are_attached_before_mapping_with_stable_names() -> None:
    constraints = {
        constraint.name: constraint for constraint in ConstraintChild.__table__.constraints
    }

    assert "uq_constraint_children_identity" in constraints
    assert "pk_constraint_children" in constraints
    assert "ck_constraint_children_alias_nonempty" in constraints
    assert "fk_constraint_children_parent" in constraints
    assert {index.name for index in ConstraintChild.__table__.indexes} == {
        "ix_constraint_children_relation_alias"
    }


def test_sqlite_creates_and_enforces_all_constraint_families() -> None:
    runtime = testing_database_for([ConstraintChild, ConstraintParent]).build()

    inspected = inspect(runtime.engine)
    foreign_keys = inspected.get_foreign_keys("constraint_children")
    uniques = inspected.get_unique_constraints("constraint_children")
    checks = inspected.get_check_constraints("constraint_children")
    indexes = inspected.get_indexes("constraint_children")

    assert foreign_keys[0]["name"] == "fk_constraint_children_parent"
    assert foreign_keys[0]["referred_table"] == "constraint_parents"
    assert any(entry["name"] == "uq_constraint_children_identity" for entry in uniques)
    assert any(entry["name"] == "ck_constraint_children_alias_nonempty" for entry in checks)
    assert any(entry["name"] == "ix_constraint_children_relation_alias" for entry in indexes)

    child_insert = (
        "INSERT INTO constraint_children "
        "(id, created_at, updated_at, parent_id, alias, relation) "
        "VALUES (?, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, ?, ?, ?)"
    )
    with runtime.engine.begin() as connection:
        connection.exec_driver_sql(
            "INSERT INTO constraint_parents "
            "(id, created_at, updated_at, subject_key) "
            "VALUES ('parent', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, 'subject')"
        )
        connection.exec_driver_sql(
            child_insert,
            ("child", "parent", "alias", "related"),
        )

    invalid_rows = (
        ("child", "parent", "other", "other"),  # primary key
        ("child-2", "parent", "alias", "related"),  # composite unique
        ("child-3", "parent", "", "other"),  # check
        ("child-4", "parent", None, "other"),  # not null
        ("child-5", "missing", "valid", "other"),  # foreign key
    )
    for row in invalid_rows:
        with pytest.raises(IntegrityError):
            with runtime.engine.begin() as connection:
                connection.exec_driver_sql(child_insert, row)


def test_sqlite_supports_composite_primary_foreign_keys_and_unique_indexes() -> None:
    runtime = testing_database_for([CompositeConstraintChild, CompositeConstraintParent]).build()

    inspected = inspect(runtime.engine)
    parent_pk = inspected.get_pk_constraint("composite_constraint_parents")
    child_fk = inspected.get_foreign_keys("composite_constraint_children")[0]
    child_index = inspected.get_indexes("composite_constraint_children")[0]

    assert parent_pk == {
        "constrained_columns": ["namespace", "external_id"],
        "name": "pk_composite_constraint_parents",
    }
    assert child_fk["name"] == "fk_composite_constraint_children_parent"
    assert child_fk["constrained_columns"] == ["parent_namespace", "parent_external_id"]
    assert child_fk["referred_columns"] == ["namespace", "external_id"]
    assert child_fk["options"] == {"onupdate": "CASCADE"}
    assert child_index["name"] == "uq_composite_constraint_children_lookup"
    assert child_index["unique"] == 1

    with runtime.engine.begin() as connection:
        connection.exec_driver_sql(
            "INSERT INTO composite_constraint_parents "
            "(namespace, external_id, created_at, updated_at) "
            "VALUES ('tenant', 'parent', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
        )
        connection.exec_driver_sql(
            "INSERT INTO composite_constraint_children "
            "(id, created_at, updated_at, parent_namespace, parent_external_id, lookup_key) "
            "VALUES ('child', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, 'tenant', 'parent', 'lookup')"
        )

    with pytest.raises(IntegrityError):
        with runtime.engine.begin() as connection:
            connection.exec_driver_sql(
                "INSERT INTO composite_constraint_children "
                "(id, created_at, updated_at, parent_namespace, parent_external_id, lookup_key) "
                "VALUES ('duplicate', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, "
                "'tenant', 'parent', 'lookup')"
            )

    with pytest.raises(IntegrityError):
        with runtime.engine.begin() as connection:
            connection.exec_driver_sql(
                "INSERT INTO composite_constraint_children "
                "(id, created_at, updated_at, parent_namespace, parent_external_id, lookup_key) "
                "VALUES ('orphan', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, "
                "'tenant', 'missing', 'other')"
            )


def test_column_foreign_keys_and_unique_flags_are_named_and_enforced() -> None:
    runtime = testing_database_for([ColumnConstraintChild, ConstraintParent]).build()

    inspected = inspect(runtime.engine)
    foreign_key = inspected.get_foreign_keys("column_constraint_children")[0]
    unique = inspected.get_unique_constraints("column_constraint_children")[0]

    assert foreign_key["name"] == "fk_column_constraint_children_parent_id"
    assert foreign_key["referred_table"] == "constraint_parents"
    assert foreign_key["options"] == {"ondelete": "CASCADE"}
    assert unique["name"] == "uq_column_constraint_children_external_key"

    with runtime.engine.begin() as connection:
        connection.exec_driver_sql(
            "INSERT INTO constraint_parents "
            "(id, created_at, updated_at, subject_key) "
            "VALUES ('parent', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, 'subject')"
        )
        connection.exec_driver_sql(
            "INSERT INTO column_constraint_children "
            "(id, created_at, updated_at, parent_id, external_key) "
            "VALUES ('child', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, 'parent', 'external')"
        )

    with pytest.raises(IntegrityError):
        with runtime.engine.begin() as connection:
            connection.exec_driver_sql(
                "INSERT INTO column_constraint_children "
                "(id, created_at, updated_at, parent_id, external_key) "
                "VALUES ('duplicate', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, "
                "'parent', 'external')"
            )

    with pytest.raises(IntegrityError):
        with runtime.engine.begin() as connection:
            connection.exec_driver_sql(
                "INSERT INTO column_constraint_children "
                "(id, created_at, updated_at, parent_id, external_key) "
                "VALUES ('orphan', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, "
                "'missing', 'other')"
            )


def test_freeze_serializes_declared_constraints_and_indexes_without_legacy_magic() -> None:
    entry = build_model_entry(ConstraintChild)

    assert entry["primary_key"] == {
        "columns": ["id"],
        "name": "pk_constraint_children",
    }
    assert entry["unique_constraints"] == [
        {
            "columns": ["parent_id", "alias", "relation"],
            "name": "uq_constraint_children_identity",
        }
    ]
    assert entry["checks"] == [
        {
            "name": "ck_constraint_children_alias_nonempty",
            "sqltext": "length ( alias ) > 0",
        }
    ]
    assert entry["fks"] == [
        {
            "columns": ["parent_id"],
            "references": ["constraint_parents.id"],
            "name": "fk_constraint_children_parent",
            "on_delete": "CASCADE",
        }
    ]
    assert entry["indexes"] == [
        {
            "fields": ["relation", "alias"],
            "name": "ix_constraint_children_relation_alias",
            "unique": False,
        }
    ]


def test_constraint_declaration_rejects_unknown_local_fields() -> None:
    with pytest.raises(RuntimeError, match="unknown field 'missing'"):

        class InvalidConstraintField(BaseModel):
            __tablename__ = "invalid_constraint_field"
            value: str
            __constraints__ = [
                UniqueConstraint("missing", name="uq_invalid_constraint_field_missing")
            ]

    with pytest.raises(RuntimeError, match="unknown field 'missing'"):

        class InvalidCheckConstraintField(BaseModel):
            __tablename__ = "invalid_check_constraint_field"
            value: str
            __constraints__ = [
                CheckConstraint(
                    "length(missing) > 0",
                    name="ck_invalid_check_constraint_field_missing",
                )
            ]


def test_constraint_declaration_requires_stable_names() -> None:
    with pytest.raises(RuntimeError, match="must declare a non-empty name"):

        class AnonymousConstraint(BaseModel):
            __tablename__ = "anonymous_constraint"
            value: str
            __constraints__ = [UniqueConstraint("value")]


def test_constraint_declaration_rejects_duplicate_names() -> None:
    with pytest.raises(RuntimeError, match="duplicate constraint name"):

        class DuplicateConstraintName(BaseModel):
            __tablename__ = "duplicate_constraint_name"
            first: str
            second: str
            __constraints__ = [
                UniqueConstraint("first", name="uq_duplicate_constraint"),
                UniqueConstraint("second", name="uq_duplicate_constraint"),
            ]


def test_index_declaration_rejects_invalid_fields_and_duplicate_names() -> None:
    with pytest.raises(RuntimeError, match="unknown field 'missing'"):

        class InvalidIndexField(BaseModel):
            __tablename__ = "invalid_index_field"
            value: str
            __indexes__ = [{"fields": ["missing"], "name": "ix_invalid_index"}]

    with pytest.raises(RuntimeError, match="duplicate index name"):

        class DuplicateIndexName(BaseModel):
            __tablename__ = "duplicate_index_name"
            first: str
            second: str
            __indexes__ = [
                {"fields": ["first"], "name": "ix_duplicate"},
                {"fields": ["second"], "name": "ix_duplicate"},
            ]


@pytest.mark.parametrize(
    ("declaration", "message"),
    [
        ({"fields": "value", "name": "ix_invalid"}, "must be a list or tuple"),
        ({"fields": ["value"], "name": 7}, "name value.*must be a string"),
        ({"fields": ["value"], "unique": "yes"}, "unique value.*must be a boolean"),
        ({"fields": ["value"], "where": "value IS NOT NULL"}, "unknown keys: where"),
        ({"fields": ["value", "value"]}, "must not repeat a field"),
    ],
)
def test_index_mapping_rejects_malformed_declarations(declaration, message) -> None:
    with pytest.raises(RuntimeError, match=message):

        class InvalidIndexDeclaration(BaseModel):
            __tablename__ = f"invalid_index_declaration_{abs(hash(message))}"
            value: str
            __indexes__ = [declaration]


def test_live_database_operations_are_not_exported_from_core_schema() -> None:
    core_schema = importlib.import_module("stackemic.core.schema")

    for removed in (
        "initialize_schema",
        "missing_tables",
        "missing_columns",
        "apply_sqlite_additive_columns",
        "assert_schema_ready",
        "collect_model_metadatas",
    ):
        assert not hasattr(core_schema, removed)

    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("stackemic.core.schema.lifecycle")
