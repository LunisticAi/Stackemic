import pytest
from stackemic import GET, BaseModel, Stack, Stackemic
from stackemic.tooling.testing.helpers import testing_database_for


class _DummyModel(BaseModel):
    __tablename__ = "dummy_instance_core"
    id: int
    name: str

    @GET("")
    def list(self):
        return []


def test_stackemic_instance_basic():
    """Test that Stackemic instance is created with name and default DB metadata."""
    app = Stackemic(
        "unit_inst", stacks=[Stack(_DummyModel)], database=testing_database_for([_DummyModel])
    )
    assert app.name == "unit_inst"
    assert app.database_url == "sqlite://"
    assert app.outputs["starlette"].target is app.app
    assert app.adapter_contexts["starlette"].output_name == "starlette"


def test_stackemic_requires_stacks():
    """Test that Stackemic raises when models list is empty."""
    with pytest.raises(ValueError, match="at least one stack"):
        Stackemic("unit_inst2", stacks=[], database=testing_database_for([]))
