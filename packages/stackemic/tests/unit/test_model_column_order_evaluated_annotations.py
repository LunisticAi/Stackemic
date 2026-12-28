# This module must not use `from __future__ import annotations`: it covers
# models whose annotations Python evaluates lazily from `__annotate__`.

from stackemic import BaseModel, Stack


class _TenantFields:
    tenant: str


def _column_names(model: type) -> list[str]:
    return [column.name for column in model.__table__.columns]


def test_evaluated_annotations_column_order_matches_for_plain_and_stack_tables():
    class EvaluatedStackTable(Stack(BaseModel)):  # type: ignore[misc]
        __tablename__ = "evaluated_annotations_order_stack"
        name: str
        revision: int

    class EvaluatedPlainTable(BaseModel):
        __tablename__ = "evaluated_annotations_order_plain"
        name: str
        revision: int

    expected = ["name", "revision", "id", "created_at", "updated_at"]
    assert _column_names(EvaluatedStackTable) == expected
    assert _column_names(EvaluatedPlainTable) == expected


def test_mixin_after_base_model_column_order_matches_for_plain_and_stack_tables():
    class MixinStackTable(Stack(BaseModel), _TenantFields):  # type: ignore[misc]
        __tablename__ = "mixin_after_base_order_stack"
        name: str

    class MixinPlainTable(BaseModel, _TenantFields):
        __tablename__ = "mixin_after_base_order_plain"
        name: str

    expected = ["tenant", "name", "id", "created_at", "updated_at"]
    assert _column_names(MixinStackTable) == expected
    assert _column_names(MixinPlainTable) == expected
