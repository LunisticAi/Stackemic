from __future__ import annotations

import pytest
import stackemic.core.models.base as base_module
from stackemic import BaseModel


def test_base_model_fails_fast_on_unresolvable_type_annotations():
    with pytest.raises(RuntimeError, match="field extraction failed"):

        class _BadAnnotationModel(BaseModel):  # noqa: B018
            __tablename__ = "v8_bad_annotation_model"
            title: "UnknownType"  # noqa: F821


def test_base_model_fails_fast_on_orm_mapping_failures(monkeypatch):
    def _broken_map_model(*_args, **_kwargs):
        raise ValueError("orm mapping disabled for test")

    monkeypatch.setattr(base_module, "map_model", _broken_map_model)

    with pytest.raises(RuntimeError, match="SQLAlchemy mapping failed"):

        class _BrokenMappingModel(BaseModel):  # noqa: B018
            __tablename__ = "v8_broken_mapping_model"
            id: int


def test_base_model_without_tablename_is_reusable_and_unmapped():
    class _ReusableModel(BaseModel):
        id: int

    assert not hasattr(_ReusableModel, "__table__")


def test_base_model_fails_fast_when_concrete_model_removes_inherited_id():
    with pytest.raises(
        RuntimeError,
        match=r"Concrete BaseModel _NoID must expose id through BaseModel or an explicit override\.",
    ):

        class _NoID(BaseModel):  # noqa: B018
            __tablename__ = "v8_no_id"
            id = None
