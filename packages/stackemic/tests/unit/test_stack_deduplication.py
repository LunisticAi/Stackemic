from stackemic import BaseModel
from stackemic.core.models.decorators import GET
from stackemic.core.stacks.stack import Stack


def test_stack_factory_returns_fresh_class_per_call() -> None:
    class Item(BaseModel):
        __tablename__ = "items"
        id: int

    stack_one = Stack(Item)
    stack_two = Stack(Item)

    assert stack_one is not stack_two


def test_stack_factory_order_is_not_deduplicated() -> None:
    class ModelA(BaseModel):
        __tablename__ = "model_a"
        id: int

    class ModelB(BaseModel):
        __tablename__ = "model_b"
        id: int

    stack_ab = Stack(ModelA, ModelB)
    stack_ba = Stack(ModelB, ModelA)

    assert stack_ab is not stack_ba
    assert stack_ab.get_primary_basemodel() is ModelA
    assert stack_ba.get_primary_basemodel() is ModelB


def test_stack_class_metadata_is_self_contained() -> None:
    class Widget(BaseModel):
        __tablename__ = "widgets"
        id: int

        @GET("")
        def list(self):
            return []

    first = Stack(Widget)
    second = Stack(Widget)

    first_config = first.get_config()
    second_config = second.get_config()

    assert first_config is not second_config
    assert list(first_config.models.keys()) == list(second_config.models.keys())
    assert [route.path for route in first_config.routes] == [
        route.path for route in second_config.routes
    ]
