from __future__ import annotations

import pytest
from stackemic import GET, AccumulatorModel, BaseModel, Stack, Stackemic
from stackemic.adapters.sdk import Adapter, AdapterBuildResult
from stackemic.tooling.testing.helpers import testing_database_for

from packages.stackemic.tests.conftest import make_test_documentation_contribution


class _MinimalAsgiAdapter(Adapter):
    name = "minimal"
    output_kind = "asgi"

    def build(self, context):
        class BareApp:
            def __init__(self):
                from types import SimpleNamespace

                self.state = SimpleNamespace()

        return AdapterBuildResult(
            target=BareApp(),
            documentation=make_test_documentation_contribution(
                context.output_name, context.adapter_name
            ),
        )


def test_plain_persisted_model_is_valid_with_default_inherited_identity():
    class Entry(BaseModel):
        __tablename__ = "entries"
        id: int
        title: str

    app = Stackemic(
        "app",
        stacks=[Stack(Entry)],
        base_model=BaseModel,
        database=testing_database_for([Entry]),
        adapters=[_MinimalAsgiAdapter()],
    )

    assert app.base_model is BaseModel
    assert "id" in Entry.__fields__


def test_stackemic_accepts_default_base_model_with_default_model():
    class DefaultThing(BaseModel):
        __tablename__ = "default_things"
        id: int
        name: str

    app = Stackemic(
        "app",
        stacks=[Stack(DefaultThing)],
        base_model=BaseModel,
        database=testing_database_for([DefaultThing]),
        adapters=[_MinimalAsgiAdapter()],
    )

    assert app.base_model is BaseModel


def test_stackemic_defaults_to_public_base_model_without_option():
    class DefaultImplicitThing(BaseModel):
        __tablename__ = "default_implicit_things"
        name: str

    app = Stackemic(
        "app",
        stacks=[Stack(DefaultImplicitThing)],
        database=testing_database_for([DefaultImplicitThing]),
        adapters=[_MinimalAsgiAdapter()],
    )

    assert app.base_model is BaseModel


def test_stackemic_default_base_model_accepts_default_accumulator_model():
    class AppState(AccumulatorModel):
        __tablename__ = "default_app_state"

    app = Stackemic(
        "app",
        stacks=[Stack(AppState)],
        database=testing_database_for([AppState]),
        adapters=[_MinimalAsgiAdapter()],
    )

    assert app.base_model is BaseModel
    assert issubclass(AppState, app.base_model)


def test_stackemic_accepts_custom_base_model_with_matching_model():
    class UUIDBaseModel(BaseModel):
        id: str

    class UUIDThing(UUIDBaseModel):
        __tablename__ = "uuid_things"
        id: str
        name: str

    app = Stackemic(
        "app",
        stacks=[Stack(UUIDThing)],
        base_model=UUIDBaseModel,
        database=testing_database_for([UUIDThing]),
        adapters=[_MinimalAsgiAdapter()],
    )

    assert app.base_model is UUIDBaseModel


def test_stackemic_rejects_default_model_when_custom_base_required():
    class DefaultThing(BaseModel):
        __tablename__ = "default_things_rejected"
        id: int
        name: str

    class UUIDBaseModel(BaseModel):
        id: str

    with pytest.raises(
        TypeError,
        match=r"Persisted model DefaultThing must subclass configured base_model UUIDBaseModel\.",
    ):
        Stackemic(
            "app",
            stacks=[Stack(DefaultThing)],
            base_model=UUIDBaseModel,
            database=testing_database_for([DefaultThing]),
            adapters=[_MinimalAsgiAdapter()],
        )


def test_stackemic_allows_route_surface_under_custom_base_model():
    class UUIDBaseModel(BaseModel):
        id: str

    class Ping(Stack(BaseModel)):
        @GET("")
        def ping(self):
            return {"ok": True}

    app = Stackemic(
        "app",
        stacks=[Ping],
        base_model=UUIDBaseModel,
        database=testing_database_for([Ping]),
        adapters=[_MinimalAsgiAdapter()],
    )

    assert app.base_model is UUIDBaseModel
