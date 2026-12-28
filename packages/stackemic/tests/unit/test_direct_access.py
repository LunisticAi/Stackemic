from stackemic import GET, BaseModel, Stack, Stackemic
from stackemic.tooling.testing.helpers import testing_database_for


def test_direct_model_access():
    """Test that Stackemic registers models and builds config."""

    class RootModel(BaseModel):
        __tablename__ = "root_direct"
        id: int

        @GET("")
        def list(self):
            return []

    app = Stackemic(
        "unit_access", stacks=[Stack(RootModel)], database=testing_database_for([RootModel])
    )
    assert app.name == "unit_access"
    # Config should have been built with the model
    assert app.config is not None


def test_multiple_models_registered():
    """Test registering multiple models."""

    class ModelA(BaseModel):
        __tablename__ = "model_a_direct"
        id: int

        @GET("")
        def list(self):
            return []

    class ModelB(BaseModel):
        __tablename__ = "model_b_direct"
        id: int

        @GET("")
        def list(self):
            return []

    app = Stackemic(
        "unit_plugins",
        stacks=[Stack(ModelA), Stack(ModelB)],
        database=testing_database_for([ModelA, ModelB]),
    )
    assert app.config is not None
    assert len(app._stacks) == 2
