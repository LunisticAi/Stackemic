from stackemic import BaseModel
from stackemic.core.stacks.stack import Stack


def test_stack_factory_does_not_reuse_class_identity() -> None:
    class BootModel(BaseModel):
        __tablename__ = "boot_model"
        id: int

    first = Stack(BootModel)
    second = Stack(BootModel)

    assert first is not second


def test_stack_factory_produces_equivalent_config_for_same_inputs() -> None:
    class ModelA(BaseModel):
        __tablename__ = "boot_a"
        id: int

    class ModelB(BaseModel):
        __tablename__ = "boot_b"
        id: int

    stack_one = Stack(ModelA, ModelB)
    stack_two = Stack(ModelA, ModelB)

    assert stack_one.compute_hash() == stack_two.compute_hash()


def test_stack_factory_instances_remain_independent() -> None:
    class Model(BaseModel):
        __tablename__ = "boot_instance"
        id: int

    stack_a = Stack(Model)
    stack_b = Stack(Model)

    instance_a = stack_a()
    instance_b = stack_b()

    assert type(instance_a) is stack_a
    assert type(instance_b) is stack_b
    assert type(instance_a) is not type(instance_b)
