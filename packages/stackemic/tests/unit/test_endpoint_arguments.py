"""Graph-signature and exposed-argument coverage for endpoint argument contracts."""

from __future__ import annotations

import inspect
import traceback
from concurrent.futures import ThreadPoolExecutor
from enum import Enum, IntEnum, StrEnum
from types import SimpleNamespace
from typing import Annotated, Any, Literal, Optional

import pytest
from pydantic import BaseModel
from stackemic.adapters.sdk.endpoint_arguments import (
    EndpointBindingError,
    ResolvedEndpointArgument,
    bind_endpoint_arguments,
    build_endpoint_signature,
    resolve_endpoint_arguments,
)
from stackemic.adapters.sdk.endpoint_definitions import resolve_endpoint_definitions
from stackemic.core.contracts.config import ConfigGraph, ModelSpec, RouteSpec, TypeInfo
from stackemic.core.errors import ValidationError


def _route(
    handler=None,
    *,
    path="/tasks/{task_id}",
    parameters=None,
    return_type=None,
    owner="Task",
    owner_model_id=None,
    descriptions=None,
):
    return RouteSpec(
        id=f"global:{owner}:get:GET:{path}",
        owner=owner,
        owner_model_id=owner_model_id or owner,
        path=path,
        http_method="GET",
        method_name="get",
        handler=handler,
        type_info=TypeInfo(
            parameters=parameters or {},
            return_type=return_type,
            parameter_descriptions=descriptions or {},
        ),
    )


def _enum_ctx():
    graph = ConfigGraph(defer_hash=True)
    graph.add_model(
        ModelSpec(
            name="Task",
            tablename="tasks",
            enums={"status": ["pending", "active"]},
        )
    )
    return SimpleNamespace(config=graph)


def _resolve(route, arguments=None, ctx=None, interface="cli", surface_name="review"):
    return resolve_endpoint_arguments(
        ctx or SimpleNamespace(config=None),
        route,
        arguments=arguments,
        interface=interface,
        surface_name=surface_name,
    )


class ImmutableDefaultEnum(Enum):
    def __new__(cls, value: str, label: str):
        member = object.__new__(cls)
        member._value_ = value
        member.label = label
        return member

    READY = ("ready", "Ready")


class MutableValueEnum(Enum):
    SECRET = {"history": ["enum-value-secret-9113"]}


class MutableAttributeEnum(Enum):
    def __new__(cls, value: str):
        member = object.__new__(cls)
        member._value_ = value
        member.history = ["enum-attribute-secret-2448"]
        return member

    SECRET = "secret"


class MutableIntEnum(IntEnum):
    SECRET = 7


MutableIntEnum.SECRET.history = ["int-enum-secret-1138"]


class MutableStrEnum(StrEnum):
    SECRET = "secret"


MutableStrEnum.SECRET.history = ["str-enum-secret-6317"]


class NestedEnum(Enum):
    MEMBER = (MutableIntEnum.SECRET,)


class ImmutableIntEnum(IntEnum):
    READY = 1


class ImmutableStrEnum(StrEnum):
    READY = "ready"


class MutableScalarSubclass(str):
    def __new__(cls, value: str):
        instance = super().__new__(cls, value)
        instance.history = []
        return instance


class TestSignatureCompilation:
    def test_signature_parameter_names_prefer_path_variables_then_type_info(self):
        route = _route(parameters={"done": bool, "task_id": int})

        resolved = _resolve(route)

        assert [argument.name for argument in resolved] == ["task_id", "done"]
        assert resolved[0].path is True
        assert resolved[1].path is False

    def test_signature_defaults_come_from_handler_python_defaults(self):
        def get(self, task_id: int, done: bool = False):
            return None

        route = _route(handler=get, parameters={"task_id": int, "done": bool})

        resolved = _resolve(route)

        assert resolved[0].required is True
        assert resolved[0].default is inspect.Parameter.empty
        assert resolved[1].required is False
        assert resolved[1].default is False

    def test_signature_orders_required_then_optional_keyword_only(self):
        def get(self, task_id: int, limit: int = 10, done: bool = False):
            return None

        route = _route(
            handler=get,
            parameters={"task_id": int, "limit": int, "done": bool},
        )

        signature = build_endpoint_signature(_resolve(route))

        assert list(signature.parameters) == ["task_id", "limit", "done"]
        assert all(
            parameter.kind is inspect.Parameter.KEYWORD_ONLY
            for parameter in signature.parameters.values()
        )
        assert signature.parameters["task_id"].default is inspect.Parameter.empty
        assert signature.parameters["limit"].default == 10

    def test_signature_preserves_authored_path_default_and_makes_projection_optional(self):
        route = _route(parameters={"task_id": int})

        resolved = _resolve(route, {"task_id": {"default": 3}})

        assert resolved[0].default == 3
        assert resolved[0].required is False
        assert resolved[0].path is True
        signature = build_endpoint_signature(resolved)
        assert signature.parameters["task_id"].default == 3
        assert route.path == "/tasks/{task_id}"

    def test_signature_return_annotation_uses_live_route_annotation(self):
        route = _route(parameters={"task_id": int}, return_type=dict)

        signature = build_endpoint_signature(
            _resolve(route),
            return_annotation=route.type_info.return_type,
        )

        assert signature.return_annotation is dict
        assert build_endpoint_signature(_resolve(route)).return_annotation is (
            inspect.Parameter.empty
        )

    def test_signature_normalizes_serialized_string_annotations(self):
        route = _route(parameters={"task_id": "int", "done": "weird"})

        resolved = _resolve(route)

        assert resolved[0].annotation is int
        assert resolved[1].annotation is Any
        signature = build_endpoint_signature(resolved)
        assert signature.parameters["task_id"].annotation is int

    def test_signature_keeps_annotated_constraints(self):
        constraint = Annotated[int, "positive"]
        route = _route(parameters={"task_id": constraint})

        resolved = _resolve(route)

        assert resolved[0].annotation is constraint

    def test_signature_records_original_and_public_names(self):
        route = _route(parameters={"task_id": int, "done": bool})

        resolved = _resolve(route, {"done": {"name": "is_done"}})

        assert isinstance(resolved[0], ResolvedEndpointArgument)
        assert (resolved[0].name, resolved[0].public_name) == ("task_id", "task_id")
        assert (resolved[1].name, resolved[1].public_name) == ("done", "is_done")
        signature = build_endpoint_signature(resolved)
        assert list(signature.parameters) == ["task_id", "is_done"]


class TestArgumentDescriptions:
    def test_omitted_description_inherits_graph_parameter_description(self):
        route = _route(
            parameters={"task_id": int, "done": bool},
            descriptions={"task_id": "Task identifier", "done": "Completion flag"},
        )

        resolved = _resolve(route)

        assert resolved[0].name == "task_id"
        assert resolved[0].description == "Task identifier"
        assert resolved[1].description == "Completion flag"

    def test_argument_without_graph_description_stays_none(self):
        route = _route(
            parameters={"task_id": int, "done": bool},
            descriptions={"task_id": "Task identifier"},
        )

        resolved = _resolve(route)

        assert resolved[0].description == "Task identifier"
        assert resolved[1].name == "done"
        assert resolved[1].description is None

    def test_blank_or_non_string_graph_descriptions_are_absent(self):
        route = _route(
            parameters={"task_id": int, "done": bool},
            descriptions={"task_id": "   ", "done": 5},
        )

        resolved = _resolve(route)

        assert resolved[0].description is None
        assert resolved[1].description is None

    def test_explicit_description_overrides_graph_inheritance(self):
        route = _route(
            parameters={"task_id": int, "done": bool},
            descriptions={"task_id": "Task identifier", "done": "Completion flag"},
        )

        resolved = _resolve(route, {"task_id": {"description": "Custom task id"}})

        assert resolved[0].description == "Custom task id"
        assert resolved[1].description == "Completion flag"

    def test_explicit_none_suppresses_inherited_description(self):
        route = _route(
            parameters={"task_id": int},
            descriptions={"task_id": "Task identifier"},
        )

        resolved = _resolve(route, {"task_id": {"description": None}})

        assert resolved[0].description is None

    def test_explicit_empty_description_suppresses_inherited_description(self):
        route = _route(
            parameters={"task_id": int, "done": bool},
            descriptions={"task_id": "Task identifier", "done": "Completion flag"},
        )

        resolved = _resolve(
            route,
            {"task_id": {"description": ""}, "done": {"description": "   "}},
        )

        assert resolved[0].description is None
        assert resolved[1].description is None

    def test_explicit_non_string_description_is_rejected(self):
        route = _route(parameters={"task_id": int})

        with pytest.raises(TypeError, match="description"):
            _resolve(route, {"task_id": {"description": 5}})

    def test_alias_lookup_prefers_original_name_then_public_alias(self):
        route = _route(
            path="/tasks/{task_id}/{owner_id}",
            parameters={"task_id": int, "owner_id": int},
            descriptions={
                "task_id": "Original-name text",
                "owner": "Alias text",
            },
        )

        resolved = _resolve(
            route,
            {"task_id": {"name": "task"}, "owner_id": {"name": "owner"}},
        )

        assert resolved[0].public_name == "task"
        assert resolved[0].description == "Original-name text"
        assert resolved[1].public_name == "owner"
        assert resolved[1].description == "Alias text"

    def test_hidden_argument_inherits_description_and_stays_protected(self):
        def get(self, task_id: int, token: str = "secret"):
            return None

        route = _route(
            handler=get,
            parameters={"task_id": int, "token": str},
            descriptions={"token": "Protected bearer token"},
        )

        resolved = _resolve(route, {"token": {"hidden": True}})

        assert resolved[1].hidden is True
        assert resolved[1].description == "Protected bearer token"
        bound = bind_endpoint_arguments(
            resolved, {"task_id": 1}, interface="cli", surface_name="review"
        )
        assert bound["token"] == "secret"
        with pytest.raises(EndpointBindingError, match="protected hidden argument"):
            bind_endpoint_arguments(
                resolved, {"task_id": 1, "token": "x"}, interface="cli", surface_name="review"
            )

    def test_resolution_does_not_mutate_graph_parameter_descriptions(self):
        descriptions = {"task_id": "Task identifier"}
        route = _route(parameters={"task_id": int}, descriptions=descriptions)

        _resolve(route, {"task_id": {"name": "task", "default": 3}})

        assert route.type_info.parameter_descriptions is descriptions
        assert descriptions == {"task_id": "Task identifier"}

    def test_described_argument_keeps_default_validation_and_projection(self):
        def get(self, task_id: int = 1, done: bool = False):
            return None

        route = _route(
            handler=get,
            parameters={"task_id": int, "done": bool},
            descriptions={"task_id": "Task identifier", "done": "Completion flag"},
        )

        resolved = _resolve(route, {"task_id": {"description": "Custom", "default": 3}})

        assert resolved[0].description == "Custom"
        assert resolved[0].default == 3
        assert resolved[0].required is False
        assert resolved[1].description == "Completion flag"
        signature = build_endpoint_signature(resolved)
        assert signature.parameters["task_id"].annotation is int

    def test_described_argument_defaults_stay_isolated_per_call(self):
        route = _route(
            parameters={"task_id": int, "done": list},
            descriptions={"done": "Status filter"},
        )

        resolved = _resolve(route, {"done": {"description": "Authored filter", "default": ["a"]}})
        assert resolved[1].description == "Authored filter"
        first = bind_endpoint_arguments(
            resolved, {"task_id": 1}, interface="cli", surface_name="review"
        )
        first["done"].append("b")
        second = bind_endpoint_arguments(
            resolved, {"task_id": 2}, interface="cli", surface_name="review"
        )

        assert first["done"] == ["a", "b"]
        assert second["done"] == ["a"]


class TestAliases:
    def test_alias_public_name_replaces_original_in_signature(self):
        route = _route(handler=None, path="/tasks", parameters={"done": bool})

        resolved = _resolve(route, {"done": {"name": "completed"}})

        assert resolved[0].public_name == "completed"
        signature = build_endpoint_signature(resolved)
        assert list(signature.parameters) == ["completed"]

    def test_alias_must_be_identifier_and_not_keyword(self):
        route = _route(path="/tasks", parameters={"done": bool})

        with pytest.raises(ValueError, match="valid Python identifier"):
            _resolve(route, {"done": {"name": "is-done"}})

        with pytest.raises(ValueError, match="valid Python identifier"):
            _resolve(route, {"done": {"name": "class"}})

        with pytest.raises(TypeError):
            _resolve(route, {"done": {"name": 5}})

    def test_alias_collision_among_exposed_parameters_is_rejected(self):
        route = _route(path="/tasks", parameters={"done": bool, "failed": bool})

        with pytest.raises(ValueError, match="duplicate public name 'is_done'"):
            _resolve(route, {"done": {"name": "is_done"}, "failed": {"name": "is_done"}})

    def test_alias_colliding_with_exposed_original_name_is_rejected(self):
        route = _route(path="/tasks", parameters={"done": bool, "failed": bool})

        with pytest.raises(ValueError, match="duplicate public name 'failed'"):
            _resolve(route, {"done": {"name": "failed"}})

    def test_alias_rejected_on_hidden_argument(self):
        route = _route(path="/tasks", parameters={"done": bool})

        with pytest.raises(ValueError, match="hidden argument"):
            _resolve(route, {"done": {"hidden": True, "name": "is_done"}})


class TestDefaults:
    def test_default_override_replaces_inherited_python_default(self):
        def get(self, task_id: int, done: bool = True):
            return None

        route = _route(handler=get, parameters={"task_id": int, "done": bool})

        resolved = _resolve(route, {"done": {"default": False}})

        assert resolved[1].default is False

    def test_default_none_is_explicit_and_makes_argument_optional(self):
        route = _route(path="/tasks", parameters={"marker": Optional[str]})

        resolved = _resolve(route, {"marker": {"default": None}})

        assert resolved[0].required is False
        assert resolved[0].default is None

    def test_default_none_against_non_optional_annotation_is_rejected(self):
        route = _route(path="/tasks", parameters={"marker": str})

        with pytest.raises(ValueError, match="Invalid default"):
            _resolve(route, {"marker": {"default": None}})

    def test_default_validated_against_live_annotation(self):
        route = _route(path="/tasks", parameters={"limit": int})
        secret = "constant-secret-4815"

        with pytest.raises(ValueError) as excinfo:
            _resolve(route, {"limit": {"default": secret}})

        assert str(excinfo.value) == "Invalid default for argument 'limit'."
        assert secret not in "".join(
            traceback.format_exception(
                type(excinfo.value), excinfo.value, excinfo.value.__traceback__
            )
        )

        resolved = _resolve(route, {"limit": {"default": 5}})
        assert resolved[0].default == 5

    def test_unsupported_annotation_validator_is_rejected_without_leaking_cause(self):
        secret = "validator-secret-8231"

        class Unsupported:
            @classmethod
            def __get_pydantic_core_schema__(cls, _source, _handler):
                raise RuntimeError(secret)

        route = _route(path="/tasks", parameters={"value": Unsupported})

        with pytest.raises(ValueError) as excinfo:
            _resolve(route)

        assert str(excinfo.value) == "Unsupported validator for argument 'value'."
        rendered = "".join(
            traceback.format_exception(
                type(excinfo.value), excinfo.value, excinfo.value.__traceback__
            )
        )
        assert secret not in rendered
        assert excinfo.value.__suppress_context__ is True

    @pytest.mark.parametrize(
        "member", [ImmutableDefaultEnum.READY, ImmutableIntEnum.READY, ImmutableStrEnum.READY]
    )
    def test_immutable_enum_default_is_accepted(self, member):
        route = _route(path="/tasks", parameters={"state": type(member)})

        arguments = _resolve(route, {"state": {"default": member}})
        payload = bind_endpoint_arguments(arguments, {}, interface="cli", surface_name="review")

        assert arguments[0].default is member
        assert payload["state"] is member

    @pytest.mark.parametrize(
        "member",
        [
            MutableValueEnum.SECRET,
            MutableAttributeEnum.SECRET,
            MutableIntEnum.SECRET,
            MutableStrEnum.SECRET,
            NestedEnum.MEMBER,
            (MutableStrEnum.SECRET,),
        ],
    )
    def test_mutable_enum_default_is_rejected_during_compilation(self, member):
        annotation = type(member) if isinstance(member, Enum) else Any
        route = _route(path="/tasks", parameters={"state": annotation})

        with pytest.raises(ValueError) as excinfo:
            _resolve(route, {"state": {"default": member}})

        assert str(excinfo.value) == "Unable to isolate default for argument 'state'."
        rendered = "".join(
            traceback.format_exception(
                type(excinfo.value), excinfo.value, excinfo.value.__traceback__
            )
        )
        assert "enum-value-secret-9113" not in rendered
        assert "enum-attribute-secret-2448" not in rendered
        assert "int-enum-secret-1138" not in rendered
        assert "str-enum-secret-6317" not in rendered

    def test_mutable_scalar_subclass_is_not_considered_immutable(self):
        route = _route(path="/tasks", parameters={"state": Any})
        value = MutableScalarSubclass("sample")
        value.history.append("author")

        arguments = _resolve(route, {"state": {"default": value}})
        first = bind_endpoint_arguments(arguments, {}, interface="cli", surface_name="review")
        first["state"].history.append("first")
        second = bind_endpoint_arguments(arguments, {}, interface="cli", surface_name="review")

        assert second["state"].history == ["author"]
        assert first["state"] is not second["state"]

    def test_default_arguments_container_shapes_are_validated(self):
        route = _route(path="/tasks", parameters={"done": bool})

        with pytest.raises(TypeError, match="arguments must be a dictionary"):
            _resolve(route, ["done"])

        with pytest.raises(TypeError, match="must map to a dictionary"):
            _resolve(route, {"done": "hidden"})

        with pytest.raises(TypeError, match="unknown option 'kind'"):
            _resolve(route, {"done": {"kind": "option"}})

    def test_default_key_for_unknown_parameter_is_rejected(self):
        route = _route(path="/tasks", parameters={"done": bool})

        with pytest.raises(ValueError, match="unknown argument 'nonexistent'"):
            _resolve(route, {"nonexistent": {"default": 1}})


class TestEnumConstraints:
    def test_enum_constraints_project_literal_annotation(self):
        route = _route(
            path="/tasks",
            parameters={"status": str},
            owner_model_id="global:Task",
        )

        resolved = _resolve(route, ctx=_enum_ctx())

        annotation = resolved[0].annotation
        assert annotation == Literal["pending", "active"]

    def test_enum_labeled_dict_and_list_forms_are_supported(self):
        graph = ConfigGraph(defer_hash=True)
        graph.add_model(
            ModelSpec(
                name="Task",
                tablename="tasks",
                enums={
                    "status": {"pending": {"label": "Pending"}, "active": {"label": "Active"}},
                    "level": ("low", "high"),
                },
            )
        )
        ctx = SimpleNamespace(config=graph)
        route = _route(
            path="/tasks",
            parameters={"status": str, "level": str},
            owner_model_id="global:Task",
        )

        resolved = _resolve(route, ctx=ctx)

        assert resolved[0].annotation == Literal["pending", "active"]
        assert resolved[1].annotation == Literal["low", "high"]

    def test_default_for_enum_parameter_must_be_allowed_value(self):
        route = _route(path="/tasks", parameters={"status": str}, owner_model_id="global:Task")

        with pytest.raises(ValueError, match="Invalid default"):
            _resolve(route, {"status": {"default": "nope"}}, ctx=_enum_ctx())

        resolved = _resolve(route, {"status": {"default": "pending"}}, ctx=_enum_ctx())
        assert resolved[0].default == "pending"


class TestNullability:
    def test_nullable_without_default_remains_required(self):
        route = _route(parameters={"done": Optional[bool]})

        resolved = _resolve(route)

        assert resolved[0].required is True
        assert resolved[0].default is inspect.Parameter.empty
        signature = build_endpoint_signature(resolved)
        assert signature.parameters["done"].default is inspect.Parameter.empty

    def test_nullable_with_python_default_is_optional(self):
        def get(self, done: Optional[bool] = None):
            return None

        route = _route(handler=get, path="/tasks", parameters={"done": Optional[bool]})

        resolved = _resolve(route)

        assert resolved[0].required is False
        assert resolved[0].default is None

    def test_untyped_parameter_remains_any_and_required_without_default(self):
        route = _route(parameters={})

        resolved = _resolve(route)

        assert resolved[0].annotation is Any
        assert resolved[0].required is True


class TestHiddenBindings:
    def _arguments(self, arguments=None, handler=None, ctx=None):
        route = _route(
            handler=handler,
            path="/tasks/{task_id}",
            parameters={"task_id": int, "done": bool},
        )
        return _resolve(route, arguments, ctx=ctx)

    def test_binding_maps_public_aliases_back_to_original_names(self):
        arguments = self._arguments({"done": {"name": "completed"}})

        payload = bind_endpoint_arguments(
            arguments,
            {"completed": True, "task_id": 3},
            interface="cli",
            surface_name="review",
        )

        assert payload == {"task_id": 3, "done": True}

    def test_binding_supplies_exposed_defaults_for_omitted_inputs(self):
        def get(self, task_id: int, done: bool = False):
            return None

        arguments = self._arguments(handler=get)

        payload = bind_endpoint_arguments(
            arguments, {"task_id": 3}, interface="cli", surface_name="review"
        )

        assert payload == {"task_id": 3, "done": False}

    def test_binding_rejects_unexpected_input_keys_before_invoking_factory(self):
        calls = []
        arguments = self._arguments(
            {"done": {"hidden": True, "default_factory": lambda: calls.append(1)}}
        )

        with pytest.raises(EndpointBindingError, match="unexpected input key 'bogus'"):
            bind_endpoint_arguments(
                arguments,
                {"task_id": 3, "bogus": 1},
                interface="cli",
                surface_name="review",
            )

        assert calls == []

    def test_binding_rejects_protected_hidden_names_before_invoking_factory(self):
        calls = []
        arguments = self._arguments(
            {"done": {"hidden": True, "default_factory": lambda: calls.append(1)}}
        )

        with pytest.raises(EndpointBindingError, match="protected hidden argument 'done'"):
            bind_endpoint_arguments(
                arguments,
                {"task_id": 3, "done": True},
                interface="cli",
                surface_name="review",
            )

        assert calls == []

    def test_binding_never_replaces_caller_supplied_hidden_value(self):
        arguments = self._arguments({"done": {"hidden": True, "default": False}})

        with pytest.raises(EndpointBindingError, match="protected hidden argument 'done'"):
            bind_endpoint_arguments(
                arguments,
                {"task_id": 3, "done": True},
                interface="cli",
                surface_name="review",
            )

    def test_binding_resolves_factory_exactly_once_per_call(self):
        calls = []
        route = _route(
            path="/tasks/{task_id}",
            parameters={"task_id": int, "marker": str},
        )
        arguments = _resolve(
            route,
            {"marker": {"hidden": True, "default_factory": lambda: calls.append(1) or "secret"}},
        )

        first = bind_endpoint_arguments(
            arguments, {"task_id": 3}, interface="cli", surface_name="review"
        )
        second = bind_endpoint_arguments(
            arguments, {"task_id": 4}, interface="cli", surface_name="review"
        )

        assert len(calls) == 2
        assert first["marker"] == "secret"
        assert second["marker"] == "secret"

    @pytest.mark.parametrize("error_type", [ValueError, EndpointBindingError])
    def test_binding_sanitizes_factory_failure_and_suppresses_exception_chain(self, error_type):
        secret = f"factory-secret-{error_type.__name__}-1997"
        cause_secret = f"factory-cause-{error_type.__name__}-8102"

        def boom():
            try:
                raise RuntimeError(cause_secret)
            except RuntimeError as exc:
                raise error_type(secret) from exc

        arguments = self._arguments({"done": {"hidden": True, "default_factory": boom}})

        with pytest.raises(EndpointBindingError) as excinfo:
            bind_endpoint_arguments(
                arguments, {"task_id": 3}, interface="cli", surface_name="review"
            )

        assert str(excinfo.value) == "Hidden value factory failed for argument 'done'."
        rendered = "".join(
            traceback.format_exception(
                type(excinfo.value), excinfo.value, excinfo.value.__traceback__
            )
        )
        assert secret not in rendered
        assert cause_secret not in rendered
        assert excinfo.value.__suppress_context__ is True

    def test_binding_does_not_catch_factory_base_exceptions(self):
        class StopFactory(BaseException):
            pass

        def stop():
            raise StopFactory

        arguments = self._arguments({"done": {"hidden": True, "default_factory": stop}})

        with pytest.raises(StopFactory):
            bind_endpoint_arguments(
                arguments, {"task_id": 3}, interface="cli", surface_name="review"
            )

    def test_binding_rejects_awaitable_and_generator_results_and_closes_them(self):
        import types

        async def make_coroutine():
            return 1

        def make_generator():
            yield 1

        async def make_async_generator():
            yield 1

        class CustomAwaitable:
            def __await__(self):
                return iter(())

        coroutine = make_coroutine()
        generator = make_generator()

        cases = [
            (lambda: coroutine, coroutine),
            (lambda: make_async_generator(), None),
            (lambda: generator, generator),
            (lambda: CustomAwaitable(), None),
        ]
        for factory, closable in cases:
            arguments = self._arguments({"done": {"hidden": True, "default_factory": factory}})
            with pytest.raises(EndpointBindingError, match="synchronous"):
                bind_endpoint_arguments(
                    arguments, {"task_id": 3}, interface="cli", surface_name="review"
                )
            if isinstance(closable, types.CoroutineType):
                assert closable.cr_frame is None
            if isinstance(closable, types.GeneratorType):
                assert closable.gi_frame is None

    def test_binding_validates_factory_result_against_live_annotation(self):
        route = _route(
            path="/tasks",
            parameters={"marker": int},
        )
        arguments = _resolve(route, {"marker": {"hidden": True, "default_factory": lambda: "many"}})

        with pytest.raises(EndpointBindingError) as excinfo:
            bind_endpoint_arguments(arguments, {}, interface="cli", surface_name="review")

        assert str(excinfo.value) == "Invalid hidden value for argument 'marker'."
        assert "many" not in "".join(
            traceback.format_exception(
                type(excinfo.value), excinfo.value, excinfo.value.__traceback__
            )
        )
        assert excinfo.value.__suppress_context__ is True

    @pytest.mark.parametrize(
        "member",
        [
            MutableValueEnum.SECRET,
            MutableAttributeEnum.SECRET,
            MutableIntEnum.SECRET,
            MutableStrEnum.SECRET,
            NestedEnum.MEMBER,
            (MutableStrEnum.SECRET,),
        ],
    )
    def test_binding_rejects_mutable_enum_factory_results(self, member):
        annotation = type(member) if isinstance(member, Enum) else Any
        route = _route(path="/tasks", parameters={"state": annotation})
        arguments = _resolve(
            route,
            {"state": {"hidden": True, "default_factory": lambda: member}},
        )

        with pytest.raises(EndpointBindingError) as excinfo:
            bind_endpoint_arguments(arguments, {}, interface="mcp", surface_name="review")

        assert str(excinfo.value) == "Unable to isolate bound value for argument 'state'."
        rendered = "".join(
            traceback.format_exception(
                type(excinfo.value), excinfo.value, excinfo.value.__traceback__
            )
        )
        assert "enum-value-secret-9113" not in rendered
        assert "enum-attribute-secret-2448" not in rendered
        assert "int-enum-secret-1138" not in rendered
        assert "str-enum-secret-6317" not in rendered

    @pytest.mark.parametrize("member", [ImmutableIntEnum.READY, ImmutableStrEnum.READY])
    def test_binding_accepts_immutable_enum_factory_results(self, member):
        route = _route(path="/tasks", parameters={"state": type(member)})
        arguments = _resolve(route, {"state": {"hidden": True, "default_factory": lambda: member}})
        payload = bind_endpoint_arguments(arguments, {}, interface="mcp", surface_name="review")
        assert payload["state"] is member

    def test_binding_isolates_a_mutable_value_reused_by_a_factory(self):
        shared = {"nested": []}
        route = _route(path="/tasks", parameters={"state": dict[str, list[str]]})
        arguments = _resolve(
            route,
            {"state": {"hidden": True, "default_factory": lambda: shared}},
        )

        first = bind_endpoint_arguments(arguments, {}, interface="cli", surface_name="review")
        first["state"]["nested"].append("first")
        second = bind_endpoint_arguments(arguments, {}, interface="cli", surface_name="review")

        assert shared == {"nested": []}
        assert second["state"] == {"nested": []}
        assert first["state"]["nested"] is not second["state"]["nested"]

    def test_binding_copies_mutable_constant_defaults_per_invocation(self):
        route = _route(
            path="/tasks/{task_id}",
            parameters={"task_id": int, "audit": list},
        )
        arguments = _resolve(route, {"audit": {"hidden": True, "default": [{"task": 1}]}})

        first = bind_endpoint_arguments(
            arguments, {"task_id": 3}, interface="cli", surface_name="review"
        )
        first["audit"].append({"task": 2})
        second = bind_endpoint_arguments(
            arguments, {"task_id": 3}, interface="cli", surface_name="review"
        )

        assert first["audit"] != second["audit"]
        assert second["audit"] == [{"task": 1}]

    def test_nested_tuple_and_model_defaults_are_snapshotted_and_isolated(self):
        class MutablePayload(BaseModel):
            nested: list[str]

        authored = {
            "nested": [{"items": ["seed"]}],
            "tupled": (["seed"],),
            "model": MutablePayload(nested=["seed"]),
        }
        route = _route(
            path="/tasks",
            parameters={
                "nested": Any,
                "tupled": tuple[list[str]],
                "model": MutablePayload,
            },
        )
        arguments = _resolve(
            route,
            {
                "nested": {"hidden": True, "default": authored},
                "tupled": {"hidden": True, "default": authored["tupled"]},
                "model": {"hidden": True, "default": authored["model"]},
            },
        )
        authored["nested"][0]["items"].append("author-change")
        authored["tupled"][0].append("author-change")
        authored["model"].nested.append("author-change")

        first = bind_endpoint_arguments(arguments, {}, interface="cli", surface_name="review")
        first["nested"]["nested"][0]["items"].append("first-change")
        first["tupled"][0].append("first-change")
        first["model"].nested.append("first-change")
        second = bind_endpoint_arguments(arguments, {}, interface="mcp", surface_name="review")

        assert second["nested"] == {
            "nested": [{"items": ["seed"]}],
            "tupled": (["seed"],),
            "model": MutablePayload(nested=["seed"]),
        }
        assert second["tupled"] == (["seed"],)
        assert second["model"] == MutablePayload(nested=["seed"])
        assert first["nested"] is not second["nested"]
        assert first["nested"]["nested"][0]["items"] is not second["nested"]["nested"][0]["items"]
        assert first["tupled"][0] is not second["tupled"][0]
        assert first["model"] is not second["model"]

    def test_one_definition_reused_by_cli_and_mcp_has_independent_bound_values(self):
        route = _route(path="/tasks", parameters={"state": dict[str, list[str]]})
        ctx = SimpleNamespace(routes=(route,), config=None)
        authored_default = {"nested": ["seed"]}
        endpoints = {str(route.id): {"arguments": {"state": {"default": authored_default}}}}
        (cli_definition,) = resolve_endpoint_definitions(
            ctx, endpoints, interface="cli", surface_name="shared"
        )
        (mcp_definition,) = resolve_endpoint_definitions(
            ctx, endpoints, interface="mcp", surface_name="shared"
        )
        cli_arguments = _resolve(
            route,
            cli_definition.definition["arguments"],
            interface="cli",
            surface_name="shared",
        )
        mcp_arguments = _resolve(
            route,
            mcp_definition.definition["arguments"],
            interface="mcp",
            surface_name="shared",
        )
        authored_default["nested"].append("author-change")

        cli_payload = bind_endpoint_arguments(
            cli_arguments, {}, interface="cli", surface_name="shared"
        )
        cli_payload["state"]["nested"].append("cli-change")
        mcp_payload = bind_endpoint_arguments(
            mcp_arguments, {}, interface="mcp", surface_name="shared"
        )
        next_cli_payload = bind_endpoint_arguments(
            cli_arguments, {}, interface="cli", surface_name="shared"
        )

        assert mcp_payload["state"] == {"nested": ["seed"]}
        assert next_cli_payload["state"] == {"nested": ["seed"]}
        assert cli_payload["state"]["nested"] is not mcp_payload["state"]["nested"]

    def test_concurrent_bindings_receive_independent_nested_defaults(self):
        route = _route(path="/tasks", parameters={"state": dict[str, list[int]]})
        arguments = _resolve(
            route,
            {"state": {"hidden": True, "default": {"nested": []}}},
        )

        def bind_and_mutate(index: int) -> dict[str, list[int]]:
            payload = bind_endpoint_arguments(
                arguments, {}, interface="cli", surface_name="review"
            )["state"]
            payload["nested"].append(index)
            return payload

        with ThreadPoolExecutor(max_workers=8) as executor:
            values = list(executor.map(bind_and_mutate, range(24)))

        assert [value["nested"] for value in values] == [[index] for index in range(24)]
        assert len({id(value["nested"]) for value in values}) == 24

    @pytest.mark.parametrize("default", ["self", "class-state"])
    def test_unisolatable_default_is_rejected_during_compilation(self, default):
        class ReturnsSelf:
            def __deepcopy__(self, _memo):
                return self

        class SharesClassState:
            shared: list[str] = []

        value = ReturnsSelf() if default == "self" else SharesClassState()
        route = _route(path="/tasks", parameters={"state": Any})

        with pytest.raises(ValueError) as excinfo:
            _resolve(route, {"state": {"default": value}})

        assert str(excinfo.value) == "Unable to isolate default for argument 'state'."
        assert excinfo.value.__suppress_context__ is True

    def test_binding_rejects_non_mapping_inputs(self):
        arguments = self._arguments()

        with pytest.raises(TypeError, match="input must be a mapping"):
            bind_endpoint_arguments(arguments, ["task_id"], interface="cli", surface_name="review")


class TestHiddenFactoryCompilation:
    def test_hidden_factory_requires_hidden_flag(self):
        route = _route(path="/tasks", parameters={"marker": str})

        with pytest.raises(ValueError, match="hidden=True"):
            _resolve(route, {"marker": {"default_factory": lambda: "x"}})

    def test_hidden_factory_is_mutually_exclusive_with_explicit_default(self):
        route = _route(path="/tasks", parameters={"marker": str})

        with pytest.raises(ValueError, match="not both"):
            _resolve(
                route,
                {"marker": {"hidden": True, "default": "x", "default_factory": lambda: "y"}},
            )

    def test_hidden_factory_must_be_callable_synchronous_and_zero_argument(self):
        route = _route(path="/tasks", parameters={"marker": str})

        with pytest.raises(TypeError, match="callable"):
            _resolve(route, {"marker": {"hidden": True, "default_factory": "nope"}})

        async def async_factory():
            return "x"

        with pytest.raises(TypeError, match="synchronous"):
            _resolve(route, {"marker": {"hidden": True, "default_factory": async_factory}})

        class AsyncCall:
            async def __call__(self):
                return "x"

        with pytest.raises(TypeError, match="synchronous"):
            _resolve(route, {"marker": {"hidden": True, "default_factory": AsyncCall()}})

        def generator_factory():
            yield "x"

        with pytest.raises(TypeError, match="synchronous"):
            _resolve(route, {"marker": {"hidden": True, "default_factory": generator_factory}})

        def needs_argument(prefix):
            return prefix

        with pytest.raises(TypeError, match="zero arguments"):
            _resolve(route, {"marker": {"hidden": True, "default_factory": needs_argument}})

    def test_hidden_without_default_factory_or_inherited_default_is_rejected(self):
        route = _route(path="/tasks", parameters={"marker": str})

        with pytest.raises(ValueError, match="requires a default"):
            _resolve(route, {"marker": {"hidden": True}})


class TestInputValidation:
    def _arguments(self, arguments=None):
        route = _route(path="/tasks/{task_id}", parameters={"task_id": int, "done": bool})
        return _resolve(route, arguments)

    def _fields(self, exc_info):
        return [error["field"] for error in exc_info.value.details["errors"]]

    def test_validation_coerces_supplied_values_before_binding(self):
        payload = bind_endpoint_arguments(
            self._arguments({"done": {"name": "completed"}}),
            {"task_id": "3", "completed": "true"},
            interface="mcp",
            surface_name="review",
            validate_inputs=True,
        )

        assert payload == {"task_id": 3, "done": True}

    def test_validation_reports_every_invalid_or_missing_input_by_public_name(self):
        with pytest.raises(ValidationError) as exc_info:
            bind_endpoint_arguments(
                self._arguments({"done": {"name": "completed"}}),
                {"completed": "maybe"},
                interface="mcp",
                surface_name="review",
                validate_inputs=True,
            )

        assert exc_info.value.code == "request_validation_failed"
        assert str(exc_info.value) == "Request validation failed for 'task_id', 'completed'."
        assert self._fields(exc_info) == ["task_id", "completed"]
        assert "maybe" not in str(exc_info.value.details)

    def test_validation_runs_after_unexpected_keys_are_rejected(self):
        with pytest.raises(EndpointBindingError) as exc_info:
            bind_endpoint_arguments(
                self._arguments(),
                {"task_id": "many", "bogus": 1},
                interface="mcp",
                surface_name="review",
                validate_inputs=True,
            )

        assert exc_info.value.argument == "bogus"

    def test_protected_hidden_name_error_names_the_argument(self):
        with pytest.raises(EndpointBindingError) as exc_info:
            bind_endpoint_arguments(
                self._arguments({"done": {"hidden": True, "default": False}}),
                {"task_id": 3, "done": True},
                interface="mcp",
                surface_name="review",
                validate_inputs=True,
            )

        assert exc_info.value.argument == "done"

    def test_binding_without_validation_keeps_supplied_values(self):
        payload = bind_endpoint_arguments(
            self._arguments(),
            {"task_id": "3", "done": "true"},
            interface="cli",
            surface_name="review",
        )

        assert payload == {"task_id": "3", "done": "true"}
