"""An undecorated public method of a model or Stack class is a private method."""

from __future__ import annotations

import pytest
from stackemic import BaseModel, Stack, job
from stackemic.core.models.decorators import EndpointMethod


def test_an_undecorated_method_is_a_private_method_that_no_route_exposes() -> None:
    class Task(BaseModel):
        __tablename__ = "private_method_tasks"
        id: int
        title: str

        def normalize(self, title: str) -> str:
            return title.strip().lower()

    assert set(Task.get_private_methods()) == {"normalize"}
    assert "normalize" not in Task.get_http_methods()
    assert "normalize" not in Task.get_config()["http_methods"]
    assert Task.get_private_methods()["normalize"]["metadata"] == {}


def test_a_private_method_is_an_endpoint_method_and_a_normal_method_on_a_row() -> None:
    class Task(BaseModel):
        __tablename__ = "private_method_rows"
        id: int
        title: str

        def shout(self) -> str:
            return self.title.upper()

    assert isinstance(Task.__dict__["shout"], EndpointMethod)
    row = Task(id=1, title="abc")
    assert row.shout() == "ABC"


def test_staticmethod_classmethod_property_and_underscore_names_are_not_private_methods() -> None:
    class Task(BaseModel):
        __tablename__ = "private_method_exclusions"
        id: int

        @staticmethod
        def static_helper(value: int) -> int:
            return value

        @classmethod
        def class_helper(cls) -> str:
            return cls.__name__

        @property
        def computed(self) -> int:
            return 1

        def _hidden(self) -> int:
            return 2

    assert Task.get_private_methods() == {}
    assert Task.static_helper(3) == 3
    assert Task.class_helper() == "Task"


def test_a_private_method_must_declare_self() -> None:
    with pytest.raises(TypeError, match="must declare `self`"):

        class Task(BaseModel):
            __tablename__ = "private_method_no_self"
            id: int

            def helper(x) -> int:
                return 1


def test_a_function_set_on_a_model_after_creation_is_a_private_method() -> None:
    class Note(BaseModel):
        __tablename__ = "private_set_after_creation"
        id: int

    def archive(self) -> str:
        return "archived"

    Note.archive = archive
    Note._process_methods()

    assert "archive" in Note.get_private_methods()
    assert isinstance(Note.__dict__["archive"], EndpointMethod)
    assert Note().archive() == "archived"


def test_a_function_set_on_a_model_after_creation_needs_self() -> None:
    class Note(BaseModel):
        __tablename__ = "private_set_after_creation_no_self"
        id: int

    def archive(row) -> None:
        return None

    Note.archive = archive
    with pytest.raises(TypeError, match="must declare `self`"):
        Note._process_methods()


def test_a_private_method_parameter_with_a_field_name_needs_a_compatible_type() -> None:
    with pytest.raises(TypeError, match="FIELD_PARAM_TYPE_MISMATCH"):

        class Task(BaseModel):
            __tablename__ = "private_method_field_param"
            id: int
            title: str

            def retitle(self, title: int) -> str:
                return str(title)


def test_an_undecorated_method_of_a_stack_class_is_a_private_method() -> None:
    class Notes(Stack(BaseModel)):
        __tablename__ = "private_method_stack_notes"

        def helper(self) -> str:
            return "ok"

    assert set(Notes.get_private_methods()) == {"helper"}
    assert Notes.get_http_methods() == {}
    assert list(Notes.get_config().iter_routes()) == []


def test_a_subclass_inherits_the_private_methods_of_its_model_parent() -> None:
    class Parent(BaseModel):
        __tablename__ = "private_method_parent"
        id: int

        def helper(self) -> str:
            return "parent"

    class Child(Parent):
        __tablename__ = "private_method_child"

        def other(self) -> str:
            return "child"

    assert set(Child.get_private_methods()) == {"helper", "other"}


def test_processing_the_methods_twice_keeps_one_wrapper_and_the_same_registry() -> None:
    class Task(BaseModel):
        __tablename__ = "private_method_twice"
        id: int

        def helper(self) -> str:
            return "ok"

    wrapper = Task.__dict__["helper"]
    first = Task.get_private_methods()
    Task._process_methods()
    assert Task.__dict__["helper"] is wrapper
    assert Task.get_private_methods() == first


def test_a_job_on_a_root_verb_name_raises() -> None:
    with pytest.raises(TypeError, match="reserved route name"):

        class Task(Stack(BaseModel)):
            @job
            async def get(self) -> None:
                return None
