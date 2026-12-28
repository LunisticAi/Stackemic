from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Annotated, Any, Literal, Optional, get_args, get_origin

import pytest
from pydantic import Field
from sqlalchemy.orm import Mapped
from stackemic import PATCH, POST, BaseModel, Stack
from stackemic.core.contracts.typing import (
    annotations_equivalent,
    canonical_runtime_annotation,
    canonical_source_annotation,
    endpoint_type_info,
)
from stackemic.core.schema.endpoint import annotation_to_schema


@pytest.mark.parametrize(
    ("model_annotation", "endpoint_annotation"),
    (
        (str, str),
        (str | None, Optional[str]),
        (Optional[str], str | None),
        (list[str], list[str]),
        (Mapped[str | None], str | None),
        (Annotated[str, Field(min_length=1)], str),
        (dict[str, list[int | None]], dict[str, list[Optional[int]]]),
    ),
)
def test_runtime_type_equivalence_matrix(
    model_annotation: object,
    endpoint_annotation: object,
) -> None:
    assert annotations_equivalent(model_annotation, endpoint_annotation)


@pytest.mark.parametrize(
    ("model_annotation", "endpoint_annotation"),
    (
        (str, int),
        (str, Any),
        (list[str], list[int]),
        (dict[str, int], dict[str, str]),
        (str | int, str | float),
    ),
)
def test_runtime_type_mismatch_matrix(
    model_annotation: object,
    endpoint_annotation: object,
) -> None:
    assert not annotations_equivalent(model_annotation, endpoint_annotation)


def test_source_type_equivalence_normalizes_aliases_wrappers_and_forward_refs() -> None:
    aliases = {
        "Maybe": "typing.Optional",
        "ORMField": "sqlalchemy.orm.Mapped",
        "t": "typing",
        "Account": "project.models.User",
    }

    assert canonical_source_annotation("Maybe[str]", aliases=aliases) == (
        canonical_source_annotation("str | None", aliases=aliases)
    )
    assert canonical_source_annotation("ORMField[list[Account]]", aliases=aliases) == (
        canonical_source_annotation("list['project.models.User']", aliases=aliases)
    )
    assert canonical_source_annotation(
        "t.Annotated[str, Field(min_length=1)]", aliases=aliases
    ) == (canonical_source_annotation("str", aliases=aliases))


def test_source_type_equivalence_resolves_alias_chains_and_cycles_deterministically() -> None:
    aliases = {
        "Alias": "Middle",
        "Middle": "Concrete",
        "Concrete": "str",
        "DirectAny": "t.Any",
        "IndirectAny": "DirectAny",
        "t": "typing",
        "CycleA": "CycleB",
        "CycleB": "CycleA",
    }

    assert canonical_source_annotation("Alias", aliases=aliases) == (
        canonical_source_annotation("str")
    )
    assert canonical_source_annotation("IndirectAny", aliases=aliases).kind == "any"
    assert canonical_source_annotation("CycleA", aliases=aliases) == (
        canonical_source_annotation("CycleA", aliases=aliases)
    )


@pytest.mark.parametrize(
    "annotation",
    (
        tuple[str, ...],
        Callable[[int, str], bool],
        Callable[..., bool],
        Annotated[dict[str, list[int | None]], "metadata"],
        Literal["value", ...],
    ),
)
def test_runtime_and_source_canonicalization_agree_for_nested_shapes(
    annotation: object,
) -> None:
    assert canonical_runtime_annotation(annotation) == canonical_source_annotation(
        repr(annotation).replace("collections.abc.", "").replace("typing.", "")
    )


def test_endpoint_type_info_fallback_preserves_equivalent_nested_field_types() -> None:
    class FallbackOwner:
        __fields__ = {
            "values": {"python_type": tuple[str, ...]},
            "callback": {"python_type": Callable[[int, str], bool]},
            "literal": {"python_type": Literal["value", ...]},
        }

    def create(
        self,
        values: tuple[str, ...],
        callback: Callable[[int, str], bool],
        literal: Literal["value", ...],
        unresolved: MissingType,  # noqa: F821 - intentionally unresolved fallback case
    ) -> None:
        del self, values, callback, literal, unresolved

    type_info = endpoint_type_info(FallbackOwner, create)

    assert type_info.parameters["values"] == tuple[str, ...]
    assert type_info.parameters["callback"] == Callable[[int, str], bool]
    assert type_info.parameters["literal"] == Literal["value", ...]


def test_endpoint_type_info_resolves_each_annotation_independently() -> None:
    namespace: dict[str, object] = {}
    exec(
        """
from __future__ import annotations
from typing import Optional
Maybe = Optional
def create(self, value: Maybe[str], unrelated: MissingType) -> None:
    pass
""",
        namespace,
    )

    class Owner:
        __fields__ = {"value": {"python_type": str | None}}

    type_info = endpoint_type_info(Owner, namespace["create"])

    assert type_info.parameters["value"] == str | None
    assert type_info.parameters["unrelated"] == "MissingType"


def test_source_orm_wrapper_normalization_prefers_longest_qualified_prefix() -> None:
    assert canonical_source_annotation("sqlalchemy.orm.base.Mapped[str]") == (
        canonical_source_annotation("str")
    )
    assert canonical_source_annotation("stackemic.schema.Mapped[str]") == (
        canonical_source_annotation("str")
    )


def test_canonical_any_field_accepts_explicit_any_assertion() -> None:
    class Owner:
        __fields__ = {"value": {"python_type": Any}}

    def create(self, value: Any) -> None:
        del self, value

    assert endpoint_type_info(Owner, create).parameters["value"] is Any


def test_user_type_qualification_prevents_same_leaf_false_positives() -> None:
    FooUser = type("User", (), {"__module__": "foo.models"})
    BarUser = type("User", (), {"__module__": "bar.models"})

    class First:
        class User:
            pass

    class Second:
        class User:
            pass

    assert not annotations_equivalent(FooUser, BarUser)
    assert not annotations_equivalent(First.User, Second.User)
    assert canonical_source_annotation("Alias", aliases={"Alias": "foo.models.User"}) == (
        canonical_runtime_annotation(FooUser)
    )
    assert canonical_source_annotation("foo.models.User") != canonical_source_annotation(
        "bar.models.User"
    )


def test_model_field_remains_runtime_authority_for_typed_and_inferred_endpoints() -> None:
    class InferredEndpoint(BaseModel):
        values: Mapped[list[str] | None]

        @POST
        def create(self, values):
            return values

    class TypedEndpoint(BaseModel):
        values: Mapped[list[str] | None]

        @POST
        def create(self, values: Optional[list[str]]) -> Optional[list[str]]:
            return values

    inferred = InferredEndpoint.get_http_methods()["create"]["type_info"]
    typed = TypedEndpoint.get_http_methods()["create"]["type_info"]

    assert inferred["parameters"]["values"] == list[str] | None
    assert typed["parameters"]["values"] == list[str] | None
    assert annotation_to_schema(inferred["parameters"]["values"]) == annotation_to_schema(
        typed["parameters"]["values"]
    )


def test_authored_stack_model_field_remains_authoritative_when_endpoint_is_untyped() -> None:
    class InferredStack(Stack(BaseModel)):
        __tablename__ = "inferred_stack_field_authority"
        name: str

        @POST
        def create(self, name) -> dict[str, str]:
            return {"name": name}

    class TypedStack(Stack(BaseModel)):
        __tablename__ = "typed_stack_field_authority"
        name: str

        @POST
        def create(self, name: str) -> dict[str, str]:
            return {"name": name}

    inferred = InferredStack.get_http_methods()["create"]["type_info"]
    typed = TypedStack.get_http_methods()["create"]["type_info"]

    assert inferred["parameters"]["name"] is str
    assert typed["parameters"]["name"] is str
    assert annotation_to_schema(inferred["parameters"]["name"]) == (
        annotation_to_schema(typed["parameters"]["name"])
    )


def test_authored_hybrid_field_shadows_conflicting_companion_field() -> None:
    class CompanionIdentity(BaseModel):
        __tablename__ = "companion_identity_type_authority"

        id: str

    class HybridIdentity(Stack(BaseModel, CompanionIdentity)):
        __tablename__ = "hybrid_identity_type_authority"

        id: int

        @POST
        def lookup(self, id) -> int:
            return id

    type_info = HybridIdentity.get_http_methods()["lookup"]["type_info"]

    assert type_info["parameters"]["id"] is int


def test_mapped_optional_field_uses_unwrapped_orm_type_and_nullability() -> None:
    class MappedOptionalField(BaseModel):
        __tablename__ = "mapped_optional_type_contract_fields"

        value: Mapped[str | None]

    metadata = MappedOptionalField.__fields__["value"]
    column = MappedOptionalField.__table__.c.value

    assert metadata["nullable"] is True
    assert column.nullable is True
    assert str(column.type) == "VARCHAR(255)"


def test_optional_forms_and_nested_containers_match_sql_nullability() -> None:
    class OptionalForms(BaseModel):
        __tablename__ = "optional_forms_sql_nullability"

        legacy: Optional[str]
        pep604: str | None
        optional_container: list[str | None] | None
        nested_nullable_values: list[str | None]

    assert OptionalForms.__fields__["legacy"]["nullable"] is True
    assert OptionalForms.__fields__["pep604"]["nullable"] is True
    assert OptionalForms.__fields__["optional_container"]["nullable"] is True
    assert OptionalForms.__fields__["nested_nullable_values"]["nullable"] is False
    assert OptionalForms.__table__.c.legacy.nullable is True
    assert OptionalForms.__table__.c.pep604.nullable is True
    assert OptionalForms.__table__.c.optional_container.nullable is True
    assert OptionalForms.__table__.c.nested_nullable_values.nullable is False


def test_stack_surface_infers_primary_model_field_and_accepts_matching_assertion() -> None:
    class Primary(BaseModel):
        workspace_path: str | None

    class Calls(Stack(Primary)):
        @POST
        def recent(self, workspace_path: Optional[str]) -> str | None:
            return workspace_path

    route = Calls.get_config().routes[0]
    assert route.type_info.parameters["workspace_path"] == str | None


def test_incompatible_field_annotation_fails_deterministically() -> None:
    with pytest.raises(
        TypeError,
        match=(
            r"FIELD_PARAM_TYPE_MISMATCH: InvalidTypedEndpoint\.create parameter 'name' "
            r"asserts 'int', but model field 'name' resolves to 'str'"
        ),
    ):

        class InvalidTypedEndpoint(BaseModel):
            name: str

            @POST
            def create(self, name: int) -> str:
                return str(name)


def test_non_nullable_field_accepts_optional_request_nullability() -> None:
    class PatchableItem(Stack(BaseModel)):
        __tablename__ = "patchable_items_optional_request_contract"

        status: Mapped[str]

        @PATCH("{item_id}")
        def update(
            self,
            item_id: str,
            status: str | None = None,
        ) -> dict[str, str | None]:
            return {"item_id": item_id, "status": status}

    type_info = PatchableItem.get_http_methods()["update"]["type_info"]

    assert type_info["parameters"]["status"] == str | None
    assert PatchableItem.__table__.c.status.nullable is False


def test_compatible_optional_request_preserves_annotated_constraints() -> None:
    class ConstrainedPatchItem(Stack(BaseModel)):
        __tablename__ = "constrained_patch_items_optional_request_contract"

        status: Mapped[str]

        @PATCH("{item_id}")
        def update(
            self,
            item_id: str,
            status: Annotated[str | None, Field(min_length=2)] = None,
        ) -> dict[str, str | None]:
            return {"item_id": item_id, "status": status}

    annotation = ConstrainedPatchItem.get_http_methods()["update"]["type_info"]["parameters"][
        "status"
    ]

    assert get_origin(annotation) is Annotated
    assert get_args(annotation)[0] == str | None
    assert annotation_to_schema(annotation) == {
        "anyOf": [{"type": "string", "minLength": 2}, {"type": "null"}],
    }


@pytest.mark.parametrize("assertion", [int | None, str | int | None])
def test_non_nullable_field_rejects_unrelated_optional_widening(assertion: object) -> None:
    class Owner:
        __fields__ = {"status": {"python_type": str}}

    def update(self, status=None) -> None:
        del self, status

    update.__annotations__["status"] = assertion

    with pytest.raises(TypeError, match="FIELD_PARAM_TYPE_MISMATCH"):
        endpoint_type_info(Owner, update)


def test_non_nullable_field_rejects_required_nullable_request_annotation() -> None:
    class Owner:
        __fields__ = {"status": {"python_type": str}}

    def update(self, status: str | None) -> None:
        del self, status

    with pytest.raises(TypeError, match="FIELD_PARAM_TYPE_MISMATCH"):
        endpoint_type_info(Owner, update)


def test_endpoint_type_info_handles_inherited_fields_and_defaults() -> None:
    class Parent(BaseModel):
        inherited: Optional[str]

    class Child(Parent):
        @POST
        def create(self, inherited: str | None = None, limit: int = 10) -> int:
            return limit

    method = Child.get_http_methods()["create"]["original_method"]
    type_info = endpoint_type_info(Child, method)

    assert type_info.parameters == {"inherited": str | None, "limit": int}


def test_strict_mypy_fixture_accepts_compatible_typed_field_parameter() -> None:
    mypy_api = pytest.importorskip("mypy.api")
    fixture = (
        Path(__file__).parents[1] / "fixtures" / "typing" / "compatible_typed_field_endpoint.py"
    )
    stdout, stderr, exit_status = mypy_api.run(
        [
            str(fixture),
            "--config-file",
            str(Path(__file__).parents[4] / "pyproject.toml"),
            "--no-incremental",
        ]
    )

    assert exit_status == 0, f"{stdout}\n{stderr}"
