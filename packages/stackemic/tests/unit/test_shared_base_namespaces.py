"""`Stack(BaseModel, ...)` keeps the names of its companions off the base that every model inherits."""

from __future__ import annotations

from typing import Any

import pytest
from stackemic import GET, BaseModel, Constellation, Stack


@pytest.fixture(autouse=True)
def _base_model_is_unchanged() -> Any:
    before = dict(vars(BaseModel))
    yield
    after = dict(vars(BaseModel))
    for name in after.keys() - before.keys():
        delattr(BaseModel, name)
    assert after == before


def _chunk(application: str) -> type[BaseModel]:
    class Chunk(BaseModel):
        __tablename__ = f"{application}_shared_base_chunks"

        text: str

        @GET("source")
        def source(self) -> str:
            return application

    return Chunk


def test_two_stacks_can_have_companions_with_one_name() -> None:
    first, second = _chunk("first"), _chunk("second")

    stacks = [Stack(BaseModel, first), Stack(BaseModel, second)]

    assert [stack.get_injected_models()["Chunk"] for stack in stacks] == [first, second]
    for stack in stacks:
        client = stack()
        assert callable(client.chunk.source)
        assert callable(client.chunk_source)


def test_a_companion_is_not_an_attribute_of_other_models() -> None:
    Stack(BaseModel, _chunk("companion"))

    class Unrelated(BaseModel):
        __tablename__ = "shared_base_unrelated"

        name: str

    assert not hasattr(Unrelated, "chunk")
    assert BaseModel.get_model_namespaces() == {}


def test_a_constellation_is_not_an_attribute_of_other_models() -> None:
    class Notes(Constellation):
        __tablename__ = "{primary}_shared_base_notes"

        @GET("latest")
        def latest(self) -> str:
            return "latest"

    client = Stack(BaseModel, Notes)()

    assert callable(client.notes.latest)
    assert not hasattr(BaseModel, "notes")


def test_a_named_primary_still_receives_the_namespace() -> None:
    class Owner(BaseModel):
        __tablename__ = "shared_base_owners"

        name: str

    chunk = _chunk("named_primary")
    Stack(Owner, chunk)

    assert Owner.chunk.target_model is chunk
    assert Owner.get_model_namespaces() == {"chunk": chunk}


def test_a_namespace_does_not_replace_an_attribute_of_the_primary() -> None:
    chunk_model = _chunk("attribute")

    class Owner(BaseModel):
        __tablename__ = "shared_base_attribute_owners"

        name: str
        chunk = chunk_model

    with pytest.raises(RuntimeError, match="Owner: namespace alias 'chunk' already exists"):
        Stack(Owner, chunk_model)
    assert Owner.chunk is chunk_model


def test_one_stack_can_name_a_companion_again() -> None:
    chunk = _chunk("again")

    Stack(BaseModel, chunk, parents=(chunk,))


def test_one_stack_refuses_two_companions_with_one_name() -> None:
    with pytest.raises(RuntimeError, match="BaseModel: namespace alias 'chunk' already exists"):
        Stack(BaseModel, _chunk("left"), _chunk("right"))


def test_one_stack_accepts_two_companions_with_one_name_on_request() -> None:
    with pytest.warns(UserWarning, match="'chunk' already exists; using 'chunk_ns' instead"):
        Stack(
            BaseModel,
            _chunk("fallback_left"),
            _chunk("fallback_right"),
            namespace_collision_policy="fallback",
        )

    Stack(
        BaseModel,
        _chunk("skip_left"),
        _chunk("skip_right"),
        namespace_collision_policy="skip",
    )


def test_a_companion_cannot_have_a_reserved_or_base_name() -> None:
    class Session(BaseModel):
        __tablename__ = "shared_base_sessions"

        name: str

    class GetConfig(BaseModel):
        __tablename__ = "shared_base_get_configs"

        name: str

    with pytest.raises(RuntimeError, match="namespace alias 'session' is reserved"):
        Stack(BaseModel, Session)
    with pytest.raises(RuntimeError, match="namespace alias 'get_config' already exists"):
        Stack(BaseModel, GetConfig)
