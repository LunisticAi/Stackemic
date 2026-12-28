"""What an endpoint refuses, and the answer that its caller gets."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Any

import pytest
from pydantic import AfterValidator, Field
from sqlalchemy import select
from stackemic import GET, POST, BaseModel, Session, Stack, Stackemic, __version__
from stackemic.databases import SQLite
from stackemic.query import cursor_paginate
from stackemic.tooling.testing.helpers import LifespanTestClient


def _even(value: int) -> int:
    if value % 2:
        raise ValueError("must be even")
    return value


Positive = Annotated[int, Field(ge=1)]


class RuleItem(BaseModel):
    __tablename__ = "input_rule_items"
    name: str


class RuleItems(Stack(RuleItem)):
    @POST(auth=False)
    def scalar(self, value: Positive) -> int:
        return value

    @POST(auth=False)
    def optional(self, value: Positive | None = None) -> int | None:
        return value

    @POST(auth=False)
    def many(self, value: list[Positive]) -> list[int]:
        return value

    @POST(auth=False)
    def mapped(self, value: dict[str, Positive]) -> dict[str, int]:
        return value

    @POST(auth=False)
    def even(self, value: Annotated[int, AfterValidator(_even)]) -> int:
        return value

    @POST(auth=False)
    def described(self, value: Annotated[int, Field(description="A number")]) -> int:
        return value

    @GET(auth=False)
    def page(self, limit: int) -> dict[str, Any]:
        result = cursor_paginate(select(RuleItem), session=Session, limit=limit)
        return {"items": len(result.items)}


def _application(tmp_path: Path, **options: Any) -> Stackemic:
    return Stackemic(
        "input-rules",
        stacks=[RuleItems],
        database=SQLite(str(tmp_path / "rules.db")),
        mode="dev",
        project_root=tmp_path,
        **options,
    )


def test_a_body_value_of_the_correct_type_must_also_meet_its_constraints(tmp_path: Path) -> None:
    cases = [
        ("scalar", 1, 0),
        ("optional", None, 0),
        ("many", [1, 2], [1, 0]),
        ("mapped", {"a": 1}, {"a": 0}),
        ("even", 2, 3),
        ("described", 0, "text"),
    ]
    with LifespanTestClient(_application(tmp_path).app) as client:
        for name, accepted, refused in cases:
            answer = client.post(f"/input_rule_items/{name}", json={"value": accepted})
            assert answer.status_code < 300, (name, answer.text)
            assert answer.json() == accepted
            answer = client.post(f"/input_rule_items/{name}", json={"value": refused})
            assert answer.status_code == 422, (name, answer.text)
            assert answer.json()["detail"]["code"] == "request_validation_failed"


def test_a_page_limit_outside_its_range_is_a_client_error(tmp_path: Path) -> None:
    with LifespanTestClient(_application(tmp_path).app) as client:
        assert client.get("/input_rule_items/page", params={"limit": 1}).status_code == 200
        answer = client.get("/input_rule_items/page", params={"limit": 0})
        assert answer.status_code == 422, answer.text
        assert answer.json()["detail"]["code"] == "invalid_limit"


def test_health_reports_the_installed_version(tmp_path: Path) -> None:
    with LifespanTestClient(_application(tmp_path).app) as client:
        assert client.get("/_stackemic/health").json()["version"] == __version__


def test_a_prefix_without_a_slash_is_named_in_the_error(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="prefix must start with '/', for example '/api'"):
        _application(tmp_path, prefix="api")
    with LifespanTestClient(_application(tmp_path, prefix="/api").app) as client:
        assert client.get("/api/input_rule_items/page", params={"limit": 1}).status_code == 200
