from __future__ import annotations

import pytest
from stackemic import GET, BaseModel, Stack
from stackemic.query.filtering import FilterGroup, FilterOperator, FilterSpec


class PostFilterBool(BaseModel):
    __tablename__ = "posts_filter_bool_qp"
    id: int
    title: str
    published: bool

    @GET("")
    def list(self, published=None):
        return []


class PostFilterMulti(Stack(BaseModel)):
    __tablename__ = "posts_filter_multi_qp"

    @GET("")
    def list(self, status__in=None):
        return status__in


class PostFilterUnknown(Stack(BaseModel)):
    __tablename__ = "posts_filter_unknown_qp"

    @GET("")
    def list(self):
        return {"ok": True}


def test_query_param_filtering_config_exists() -> None:
    cfg = Stack(PostFilterBool).get_config(prefix="/api")
    assert any(route.method_name == "list" for route in cfg.routes)


def test_filter_group_refuses_an_unknown_field_like_a_single_filter() -> None:
    group = FilterGroup(
        filters=[FilterSpec("no_such_field", FilterOperator.EQ, "x")],
        combine="or",
    )
    with pytest.raises(ValueError, match="unknown field 'no_such_field'"):
        group.to_condition(PostFilterBool)
