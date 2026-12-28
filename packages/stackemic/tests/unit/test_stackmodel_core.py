from stackemic import GET, Model, Stack, Stackemic
from stackemic.tooling.testing.helpers import testing_database_for


def test_stackemic_builds_config_with_model():
    """Test that Stackemic builds config from a model with routes."""

    class Thing(Model):
        __tablename__ = "things"
        id: int
        name: str

        @GET("")
        def list_all(self):
            return []

    app = Stackemic("unit_stack", stacks=[Stack(Thing)], database=testing_database_for([Thing]))
    assert app.config is not None
    # Config should contain routes from the model
    assert len(app.config.routes) > 0
