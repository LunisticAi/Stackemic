"""
Unit tests for preserving real Python annotation objects inside route type info.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import update_wrapper
from types import FunctionType
from typing import Annotated, Any, NewType, Optional, TypedDict, TypeVar, get_args, get_origin

from pydantic import Field
from stackemic.core.contracts.config import TypeInfo
from stackemic.core.contracts.typing import UnresolvedReturnAnnotation, endpoint_type_info
from stackemic.core.stacks.config_builder import build_route_spec

try:
    from pydantic import BaseModel as PydanticModel
except Exception:  # pragma: no cover
    PydanticModel = None


class RunMetadataDetails(TypedDict):
    source: str
    request_id: str


class RunMetadataEnvelope(TypedDict):
    audit: RunMetadataDetails
    labels: dict[str, list[str]]


@dataclass
class RetryPolicy:
    max_attempts: int
    strategy: str


if PydanticModel is not None:

    class ArtifactPolicy(PydanticModel):
        policy_id: str
        retries: int
        settings: Optional[dict[str, str]] = None


class FixtureModel:
    __name__ = "Fixture"


def _type_info(method, *, owner=FixtureModel):
    return endpoint_type_info(owner, method)


class TypeInfoFixture:
    __name__ = "Fixture"
    __route__ = "fixtures"

    def create(
        self, metadata: RunMetadataEnvelope, policy: RetryPolicy, artifact: object
    ):  # pragma: no cover
        raise RuntimeError("Route spec builder should not execute this method")


def _route_spec_for_typed_signature():
    artifact_annotation = None
    if PydanticModel is not None:
        artifact_annotation = ArtifactPolicy
    else:
        artifact_annotation = object

    type_info = TypeInfo(
        parameters={
            "metadata": RunMetadataEnvelope,
            "policy": RetryPolicy,
            "artifact": artifact_annotation,
        },
        return_type=None,
    )
    return build_route_spec(
        model=TypeInfoFixture,
        method_name="create",
        method_info={
            "http_method": "POST",
            "route": "create",
            "type_info": {
                "parameters": type_info.parameters,
                "return_type": type_info.return_type,
            },
        },
    )


def test_route_spec_keeps_nested_typed_dict_annotation_object():
    spec = _route_spec_for_typed_signature()
    assert spec.type_info.parameters["metadata"] is RunMetadataEnvelope
    assert isinstance(spec.type_info.parameters["metadata"], type)


def test_route_spec_keeps_nested_dataclass_annotation_object():
    spec = _route_spec_for_typed_signature()
    assert spec.type_info.parameters["policy"] is RetryPolicy
    assert isinstance(spec.type_info.parameters["policy"], type)


def test_route_spec_keeps_pydantic_model_annotation_object():
    if PydanticModel is None:
        return
    spec = _route_spec_for_typed_signature()
    assert isinstance(spec.type_info.parameters["artifact"], type)
    assert issubclass(spec.type_info.parameters["artifact"], PydanticModel)
    assert spec.type_info.parameters["artifact"].__name__ == "ArtifactPolicy"


def test_type_info_defaults_to_none_return_type_when_missing():
    assert TypeInfo().return_type is None


def test_extract_type_info_preserves_annotated_metadata():
    def constrained(self, limit: Annotated[int, Field(ge=1, le=500)] = 50):
        return limit

    type_info = _type_info(constrained)
    annotation = type_info.parameters["limit"]

    assert get_origin(annotation) is Annotated
    assert get_args(annotation)[0] is int
    assert len(get_args(annotation)) == 2


def test_annotation_resolution_is_independent_per_endpoint_slot():
    def move_pep604(
        self,
        dst_parent_id: str | None = None,
    ) -> MissingMoveResult:  # noqa: F821 - intentional unresolved sibling
        raise RuntimeError

    def move_optional(
        self,
        dst_parent_id: Optional[str] = None,
    ) -> MissingMoveResult:  # noqa: F821 - intentional unresolved sibling
        raise RuntimeError

    for method in (move_pep604, move_optional):
        type_info = _type_info(method)

        assert type_info.parameters["dst_parent_id"] == str | None
        assert isinstance(type_info.return_type, UnresolvedReturnAnnotation)
        assert type_info.return_type.expression == "MissingMoveResult"


def test_unannotated_endpoint_parameter_is_explicit_any():
    def move(self, dst_parent_id=None):
        raise RuntimeError

    type_info = _type_info(move)

    assert type_info.parameters["dst_parent_id"] is Any


def test_unresolved_request_annotation_remains_explicit_until_transport_contract():
    def move(self, dst_parent_id: MissingParentId = None):  # noqa: F821
        raise RuntimeError

    assert _type_info(move).parameters["dst_parent_id"] == "MissingParentId"


def test_owner_namespace_resolves_nested_return_annotation():
    class Owner:
        class MoveResult(TypedDict):
            dst_parent_id: str | None

        def move(
            self,
            dst_parent_id: Optional[str] = None,
        ) -> Owner.MoveResult:
            return {"dst_parent_id": dst_parent_id}

    type_info = _type_info(Owner.move, owner=Owner)

    assert type_info.parameters["dst_parent_id"] == str | None
    assert type_info.return_type is Owner.MoveResult


def test_annotation_resolution_uses_unwrapped_handler_globals():
    def original(self, dst_parent_id: Optional[str] = None) -> dict[str, object]:
        return {"dst_parent_id": dst_parent_id}

    def detached(self, dst_parent_id=None):
        return {"dst_parent_id": dst_parent_id}

    wrapper = FunctionType(
        detached.__code__,
        {"__builtins__": __builtins__},
        name=detached.__name__,
        argdefs=detached.__defaults__,
    )
    update_wrapper(wrapper, original)

    type_info = _type_info(wrapper)

    assert type_info.parameters["dst_parent_id"] == str | None
    assert type_info.return_type == dict[str, object]


def test_owner_method_names_do_not_shadow_builtin_annotations():
    class Owner:
        def list(self) -> list[int]:
            return [1]

    type_info = _type_info(Owner.list, owner=Owner)

    assert type_info.return_type == list[int]


def test_owner_namespace_resolves_new_type_and_type_var_aliases():
    parent_id = NewType("ParentId", str)
    parent_type = TypeVar("ParentType", bound=str)

    class Owner:
        ParentId = parent_id
        ParentType = parent_type

        def move(
            self,
            dst_parent_id: Owner.ParentId,
            fallback: Owner.ParentType,
        ) -> None:
            return None

    type_info = _type_info(Owner.move, owner=Owner)

    assert type_info.parameters == {
        "dst_parent_id": parent_id,
        "fallback": parent_type,
    }


def test_serialized_return_type_is_never_promoted_into_live_route_metadata():
    route = build_route_spec(
        TypeInfoFixture,
        "create",
        {
            "http_method": "POST",
            "type_info": {
                "parameters": {},
                "return_type_str": "MissingResponse",
            },
        },
    )

    assert route.type_info.return_type is None
