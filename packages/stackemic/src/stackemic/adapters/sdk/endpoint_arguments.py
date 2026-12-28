"""Graph-derived endpoint argument contracts.

Parameter names, live annotations, graph enum constraints, Python defaults,
final public descriptions, public aliases, and required state compile once
here from the selected ``RouteSpec``, its handler signature, and the owning
model spec. Adapters consume the resolved records and signatures; they never
re-inspect handlers or model classes. No Typer or FastMCP imports live here.
"""

from __future__ import annotations

import copy
import inspect
import keyword
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from enum import Enum
from pathlib import PurePath
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, TypeAdapter
from pydantic import ValidationError as PydanticValidationError

from stackemic.core.errors import ErrorDetail, ValidationError
from stackemic.core.errors.validation import validation_error_details
from stackemic.storage.upload import accepts_upload
from stackemic.transport.routes import path_parameter_names

from .endpoint_metadata import apply_text_value

_EMPTY = inspect.Parameter.empty

_STRING_ANNOTATIONS = {
    "str": str,
    "<class 'str'>": str,
    "int": int,
    "<class 'int'>": int,
    "float": float,
    "<class 'float'>": float,
    "bool": bool,
    "<class 'bool'>": bool,
    "dict": dict,
    "<class 'dict'>": dict,
    "list": list,
    "<class 'list'>": list,
    "any": Any,
    "typing.any": Any,
}

_ARGUMENT_FIELDS = frozenset({"name", "description", "default", "hidden", "default_factory"})


class EndpointBindingError(ValueError):
    """A caller-supplied input or protected binding failed at invocation time.

    Raised only for invocation-time input and factory failures; adapters map
    it onto their own structured invocation error surfaces. Configuration
    problems (dictionary shape, compile-time constants) raise before
    publication instead. ``argument`` names the rejected input key when the
    failure belongs to one caller input.
    """

    def __init__(self, message: str, *, argument: str | None = None) -> None:
        super().__init__(message)
        self.argument = argument


@dataclass(frozen=True)
class ResolvedEndpointArgument:
    """One endpoint parameter compiled from the graph and its dictionary.

    ``name`` is the original endpoint parameter name that policies and the
    handler receive; ``public_name`` is the exposed alias. ``default`` is the
    effective default (``inspect.Parameter.empty`` when none exists). ``path``
    records transport location independently from projection required state.
    """

    name: str
    public_name: str
    annotation: Any
    default: Any
    required: bool
    path: bool
    hidden: bool = False
    description: str | None = None
    default_factory: Any = None
    validator: TypeAdapter[Any] | None = None


def resolve_endpoint_arguments(
    ctx: Any,
    route: Any,
    *,
    arguments: Mapping[str, Any] | None = None,
    interface: str,
    surface_name: str,
    selector: str | None = None,
) -> tuple[ResolvedEndpointArgument, ...]:
    """Compile one endpoint's argument contract from the selected route."""

    context = str(selector or getattr(route, "id", "") or "<unknown>")
    overrides = _argument_overrides(arguments, interface, surface_name, context)
    names = parameter_names(route)
    for key in overrides:
        if key not in names:
            raise ValueError(
                f"{interface} surface {surface_name!r} endpoint {context!r} has "
                f"unknown argument {key!r}."
            )
    defaults = route_parameter_defaults(route)
    descriptions = _route_parameter_descriptions(route)
    path_params = set(path_parameter_names(str(getattr(route, "path", ""))))

    resolved: list[ResolvedEndpointArgument] = []
    exposed_names: set[str] = set()
    for name in names:
        override = overrides.get(name, {})
        annotation = _parameter_annotation(ctx, route, name)
        hidden = _argument_hidden(override, interface, surface_name, context)
        if hidden and "name" in override:
            raise ValueError(
                f"{interface} surface {surface_name!r} endpoint {context!r} hidden "
                f"argument {name!r} cannot define a public alias {override['name']!r}."
            )
        public_name = name
        if "name" in override:
            public_name = _validate_alias(override["name"], interface, surface_name, context)
        if not hidden:
            if public_name in exposed_names:
                raise ValueError(
                    f"{interface} surface {surface_name!r} endpoint {context!r} has "
                    f"duplicate public name {public_name!r}."
                )
            exposed_names.add(public_name)

        validator = _compile_validator(name, annotation)
        has_explicit_default = "default" in override
        raw_default = override["default"] if has_explicit_default else defaults.get(name, _EMPTY)
        default = (
            _EMPTY if raw_default is _EMPTY else _validate_constant(name, validator, raw_default)
        )

        factory = None
        if "default_factory" in override:
            if not hidden:
                raise ValueError(
                    f"{interface} surface {surface_name!r} endpoint {context!r} argument "
                    f"{name!r} default_factory is supported only with hidden=True."
                )
            if has_explicit_default:
                raise ValueError(
                    f"{interface} surface {surface_name!r} endpoint {context!r} argument "
                    f"{name!r} accepts either default or default_factory, not both."
                )
            factory = _validate_factory(
                override["default_factory"], name, interface, surface_name, context
            )
        elif not hidden and default is not _EMPTY and accepts_upload(annotation):
            hidden = True  # Only an HTTP form can send a file, so the default applies.
            exposed_names.discard(public_name)
        elif hidden and default is _EMPTY:
            raise ValueError(
                f"{interface} surface {surface_name!r} endpoint {context!r} hidden "
                f"argument {name!r} requires a default, default_factory, or inherited "
                "Python default."
            )

        resolved.append(
            ResolvedEndpointArgument(
                name=name,
                public_name=public_name,
                annotation=annotation,
                default=default,
                required=default is _EMPTY and factory is None,
                path=name in path_params,
                hidden=hidden,
                description=_argument_description(
                    override,
                    _inherited_description(descriptions, name, public_name),
                    interface,
                    surface_name,
                    context,
                ),
                default_factory=factory,
                validator=validator,
            )
        )
    return tuple(resolved)


def build_endpoint_signature(
    arguments: Sequence[ResolvedEndpointArgument],
    *,
    return_annotation: Any = _EMPTY,
) -> inspect.Signature:
    """Render a native callable signature: required parameters, then optional."""

    required: list[inspect.Parameter] = []
    optional: list[inspect.Parameter] = []
    for argument in arguments:
        parameter = inspect.Parameter(
            argument.public_name,
            inspect.Parameter.KEYWORD_ONLY,
            default=_EMPTY if argument.required else argument.default,
            annotation=argument.annotation,
        )
        (required if argument.required else optional).append(parameter)
    return inspect.Signature(
        parameters=(*required, *optional),
        return_annotation=return_annotation,
    )


def parameter_names(route: Any) -> tuple[str, ...]:
    """Path variables first, then remaining ``TypeInfo`` parameter names."""

    names = list(path_parameter_names(str(getattr(route, "path", ""))))
    type_info = getattr(route, "type_info", None)
    parameters = getattr(type_info, "parameters", None)
    if isinstance(parameters, dict):
        names.extend(str(name) for name in parameters if str(name).isidentifier())
    return tuple(dict.fromkeys(names))


def route_parameter_defaults(route: Any) -> dict[str, Any]:
    """Actual Python defaults from the handler signature, keyed by name."""

    handler = getattr(route, "handler", None)
    if handler is None:
        return {}
    try:
        signature = inspect.signature(handler)
    except (NameError, TypeError, ValueError):
        return {}
    defaults: dict[str, Any] = {}
    for name, parameter in signature.parameters.items():
        if name in {"self", "cls"}:
            continue
        if parameter.kind in {
            inspect.Parameter.VAR_POSITIONAL,
            inspect.Parameter.VAR_KEYWORD,
        }:
            continue
        if parameter.default is not _EMPTY:
            defaults[name] = parameter.default
    return defaults


def route_enum_values(ctx: Any, route_spec: Any, parameter_name: str) -> tuple[str, ...]:
    """Graph enum constraint for one parameter from the owning model spec."""

    config = getattr(ctx, "config", None)
    models = getattr(config, "models", {}) if config is not None else {}
    model = (
        models.get(getattr(route_spec, "owner_model_id", None))
        if isinstance(models, dict)
        else None
    )
    enums = getattr(model, "enums", None)
    if not isinstance(enums, dict):
        return ()
    return _enum_values(enums.get(parameter_name))


def _enum_values(enum_def: Any) -> tuple[str, ...]:
    if isinstance(enum_def, dict):
        return tuple(str(value) for value in enum_def.keys())
    if isinstance(enum_def, (list, tuple)):
        values: list[str] = []
        for item in enum_def:
            if isinstance(item, dict) and len(item) == 1:
                values.append(str(next(iter(item.keys()))))
            else:
                values.append(str(item))
        return tuple(values)
    return ()


def _parameter_annotation(ctx: Any, route: Any, name: str) -> Any:
    enum_values = route_enum_values(ctx, route, name)
    if enum_values:
        return Literal.__getitem__(enum_values)
    type_info = getattr(route, "type_info", None)
    parameters = getattr(type_info, "parameters", None)
    raw = parameters.get(name) if isinstance(parameters, dict) else None
    return _normalize_annotation(raw)


def _normalize_annotation(annotation: Any) -> Any:
    """Resolve untyped and serialized annotations; keep live annotations as-is."""

    if annotation is None or annotation is _EMPTY:
        return Any
    if isinstance(annotation, str):
        return _STRING_ANNOTATIONS.get(annotation.strip().lower(), Any)
    return annotation


def _argument_overrides(
    arguments: Any, interface: str, surface_name: str, context: str
) -> dict[str, dict[str, Any]]:
    if arguments is None:
        return {}
    if not isinstance(arguments, Mapping):
        raise TypeError(
            f"{interface} surface {surface_name!r} endpoint {context!r} arguments must "
            f"be a dictionary, not {type(arguments).__name__}."
        )
    overrides: dict[str, dict[str, Any]] = {}
    for key, value in arguments.items():
        if not isinstance(key, str):
            raise TypeError(
                f"{interface} surface {surface_name!r} endpoint {context!r} argument "
                f"names must be strings, not {type(key).__name__}."
            )
        if not isinstance(value, Mapping):
            raise TypeError(
                f"{interface} surface {surface_name!r} endpoint {context!r} argument "
                f"{key!r} must map to a dictionary, not {type(value).__name__}."
            )
        for field_name in value:
            if field_name not in _ARGUMENT_FIELDS:
                raise TypeError(
                    f"{interface} surface {surface_name!r} endpoint {context!r} argument "
                    f"{key!r} has unknown option {field_name!r}."
                )
        overrides[key] = dict(value)
    return overrides


def _argument_hidden(
    override: Mapping[str, Any], interface: str, surface_name: str, context: str
) -> bool:
    hidden = override.get("hidden", False)
    if not isinstance(hidden, bool):
        raise TypeError(
            f"{interface} surface {surface_name!r} endpoint {context!r} hidden must be "
            f"a boolean, not {type(hidden).__name__}."
        )
    return hidden


def _route_parameter_descriptions(route: Any) -> dict[str, Any]:
    """Graph parameter descriptions, keyed by original parameter name."""

    type_info = getattr(route, "type_info", None)
    descriptions = getattr(type_info, "parameter_descriptions", None)
    return descriptions if isinstance(descriptions, dict) else {}


def _inherited_description(
    descriptions: Mapping[str, Any], name: str, public_name: str
) -> str | None:
    """First non-blank graph description: original name before the public alias."""

    for key in dict.fromkeys((name, public_name)):
        value = descriptions.get(key)
        if isinstance(value, str) and value.strip():
            return value
    return None


def _argument_description(
    override: Mapping[str, Any],
    inherited: str | None,
    interface: str,
    surface_name: str,
    context: str,
) -> str | None:
    """Final public description: authored text wins; null/empty suppresses."""

    if "description" not in override:
        return inherited
    description = override["description"]
    if description is None:
        return None
    description = apply_text_value(description, inherited or "")
    if description is None:
        raise TypeError(
            f"{interface} surface {surface_name!r} endpoint {context!r} description must "
            "be a string, {'append': <string>}, or None, "
            f"not {type(override['description']).__name__}."
        )
    if not description.strip():
        return None
    return description


def _validate_alias(value: Any, interface: str, surface_name: str, context: str) -> str:
    if not isinstance(value, str):
        raise TypeError(
            f"{interface} surface {surface_name!r} endpoint {context!r} alias must be "
            f"a string, not {type(value).__name__}."
        )
    _PATH_NAME_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
    if _PATH_NAME_RE.fullmatch(value) is None or keyword.iskeyword(value):
        raise ValueError(
            f"{interface} surface {surface_name!r} endpoint {context!r} alias {value!r} "
            "must be a valid Python identifier and not a keyword."
        )
    return value


def bind_endpoint_arguments(
    arguments: Sequence[ResolvedEndpointArgument],
    inputs: Mapping[str, Any],
    *,
    interface: str,
    surface_name: str,
    selector: str | None = None,
    validate_inputs: bool = False,
) -> dict[str, Any]:
    """Bind caller inputs and protected values into an original-name payload.

    Unexpected input keys and protected hidden names are rejected before any
    factory runs. With ``validate_inputs``, supplied values are validated
    against their resolved annotations and a missing required input fails;
    every failure is collected into one ``ValidationError`` with public field
    paths. Exposed public aliases map back to source names, exposed defaults
    are supplied, then hidden constants and factories resolve once, after
    transport input acceptance. Mutable constants are copied per call.
    """

    context = str(selector or "<endpoint>")
    if not isinstance(inputs, Mapping):
        raise TypeError(
            f"{interface} surface {surface_name!r} endpoint {context!r} input must be "
            f"a mapping, not {type(inputs).__name__}."
        )

    exposed: dict[str, ResolvedEndpointArgument] = {}
    hidden_args: list[ResolvedEndpointArgument] = []
    protected: set[str] = set()
    for argument in arguments:
        if argument.hidden:
            hidden_args.append(argument)
            protected.add(argument.name)
            protected.add(argument.public_name)
        else:
            exposed[argument.public_name] = argument

    for key in inputs:
        if key in protected:
            raise EndpointBindingError(
                f"{interface} surface {surface_name!r} endpoint {context!r} received "
                f"protected hidden argument {key!r}.",
                argument=str(key),
            )
        if key not in exposed:
            raise EndpointBindingError(
                f"{interface} surface {surface_name!r} endpoint {context!r} received "
                f"unexpected input key {key!r}.",
                argument=str(key),
            )

    if validate_inputs:
        inputs = _validated_inputs(exposed.values(), inputs)

    payload: dict[str, Any] = {}
    for argument in arguments:
        if argument.hidden:
            continue
        if argument.public_name in inputs:
            payload[argument.name] = _per_call_copy(inputs[argument.public_name], argument.name)
        elif argument.default is not _EMPTY:
            payload[argument.name] = _per_call_copy(argument.default, argument.name)

    for argument in hidden_args:
        if argument.default_factory is not None:
            try:
                raw_value = argument.default_factory()
            except Exception:
                raise EndpointBindingError(
                    f"Hidden value factory failed for argument {argument.name!r}."
                ) from None
            raw_value = _reject_async_result(
                raw_value, argument.name, interface, surface_name, context
            )
        elif argument.default is not _EMPTY:
            raw_value = argument.default
        else:
            raise EndpointBindingError(
                f"{interface} surface {surface_name!r} endpoint {context!r} hidden "
                f"argument {argument.name!r} has no binding value."
            )
        isolated = _per_call_copy(raw_value, argument.name)
        validated = _validate_hidden_value(argument, isolated)
        payload[argument.name] = _per_call_copy(validated, argument.name)
    return payload


def _validated_inputs(
    arguments: Iterable[ResolvedEndpointArgument],
    inputs: Mapping[str, Any],
) -> dict[str, Any]:
    validated = dict(inputs)
    errors: list[ErrorDetail] = []
    for argument in arguments:
        if argument.public_name not in inputs:
            if argument.required:
                errors.append(
                    ErrorDetail("missing", "Field required", field_name=argument.public_name)
                )
            continue
        if argument.validator is None:
            continue
        try:
            validated[argument.public_name] = argument.validator.validate_python(
                inputs[argument.public_name]
            )
        except PydanticValidationError as exc:
            errors.extend(validation_error_details(exc, field_name=argument.public_name))
    if errors:
        fields = ", ".join(dict.fromkeys(repr(error.field_name) for error in errors))
        raise ValidationError(
            f"Request validation failed for {fields}.",
            code="request_validation_failed",
            errors=errors,
        )
    return validated


_SAFE_SHARED_TYPES = (
    type(None),
    bool,
    int,
    float,
    complex,
    str,
    bytes,
    range,
    Decimal,
    UUID,
    PurePath,
    date,
    datetime,
    time,
    timedelta,
    re.Pattern,
)


def _per_call_copy(value: Any, name: str) -> Any:
    """Return a complete independent bound value or fail closed."""

    try:
        return _isolated_copy(value)
    except Exception:
        raise EndpointBindingError(
            f"Unable to isolate bound value for argument {name!r}."
        ) from None


def _snapshot_constant(value: Any, name: str) -> Any:
    """Capture a type-preserving independent default during compilation."""

    try:
        return _isolated_copy(value)
    except Exception:
        raise ValueError(f"Unable to isolate default for argument {name!r}.") from None


def _isolated_copy(value: Any) -> Any:
    isolated = copy.deepcopy(value)
    if _unsafe_object_ids(value) & _unsafe_object_ids(isolated):
        raise TypeError("copied value retains mutable identities")
    return isolated


def _unsafe_object_ids(value: Any) -> set[int]:
    identities: set[int] = set()
    visited: set[int] = set()

    def visit(item: Any) -> None:
        if isinstance(item, Enum):
            if _enum_is_immutable(item):
                return
            identities.add(id(item))
            return
        if type(item) in _SAFE_SHARED_TYPES:
            return
        item_id = id(item)
        if item_id in visited:
            return
        visited.add(item_id)
        if type(item) in (tuple, frozenset):
            for child in item:
                visit(child)
            return
        identities.add(item_id)
        if isinstance(item, Mapping):
            for key, child in item.items():
                visit(key)
                visit(child)
            return
        if isinstance(item, (list, set)):
            for child in item:
                visit(child)
            return
        attributes = getattr(item, "__dict__", None)
        if isinstance(attributes, dict):
            for child in attributes.values():
                visit(child)
        slots = getattr(type(item), "__slots__", ())
        if isinstance(slots, str):
            slots = (slots,)
        for slot in slots:
            if hasattr(item, slot):
                visit(getattr(item, slot))
        if not isinstance(item, BaseModel):
            for name, child in vars(type(item)).items():
                if name.startswith("__") or callable(child):
                    continue
                if isinstance(child, (classmethod, staticmethod, property)):
                    continue
                visit(child)

    visit(value)
    return identities


_ENUM_INTERNAL_ATTRIBUTES = frozenset({"_value_", "_name_", "__objclass__", "_sort_order_"})


def _enum_is_immutable(member: Enum) -> bool:
    seen: set[int] = set()

    def immutable(value: Any) -> bool:
        if isinstance(value, Enum):
            value_id = id(value)
            if value_id in seen:
                return True
            seen.add(value_id)
            if not immutable(value.value):
                return False
            return all(
                immutable(attribute)
                for name, attribute in vars(value).items()
                if name not in _ENUM_INTERNAL_ATTRIBUTES
            )
        if type(value) in _SAFE_SHARED_TYPES:
            return True
        value_id = id(value)
        if value_id in seen:
            return True
        seen.add(value_id)
        if type(value) in (tuple, frozenset):
            return all(immutable(item) for item in value)
        return False

    return immutable(member)


def _reject_async_result(
    value: Any, name: str, interface: str, surface_name: str, context: str
) -> Any:
    if inspect.iscoroutine(value):
        value.close()
        raise EndpointBindingError(
            f"{interface} surface {surface_name!r} endpoint {context!r} factory for "
            f"hidden argument {name!r} must return a synchronous value."
        )
    if inspect.isasyncgen(value):
        raise EndpointBindingError(
            f"{interface} surface {surface_name!r} endpoint {context!r} factory for "
            f"hidden argument {name!r} must return a synchronous value."
        )
    if inspect.isgenerator(value):
        value.close()
        raise EndpointBindingError(
            f"{interface} surface {surface_name!r} endpoint {context!r} factory for "
            f"hidden argument {name!r} must return a synchronous value."
        )
    if inspect.isawaitable(value):
        raise EndpointBindingError(
            f"{interface} surface {surface_name!r} endpoint {context!r} factory for "
            f"hidden argument {name!r} must return a synchronous value."
        )
    return value


def _validate_hidden_value(argument: ResolvedEndpointArgument, value: Any) -> Any:
    if argument.validator is None:
        return value
    try:
        return argument.validator.validate_python(value)
    except Exception:
        raise EndpointBindingError(
            f"Invalid hidden value for argument {argument.name!r}."
        ) from None


def refuse_required_uploads(
    arguments: Iterable[ResolvedEndpointArgument],
    route: Any,
    *,
    interface: str,
    surface_name: str,
) -> None:
    """Refuse an enabled endpoint whose caller must send a file: only an HTTP form can do that."""

    selector = f"{route.owner}.{route.method_name}"
    for argument in arguments:
        if not argument.hidden and accepts_upload(argument.annotation):
            raise ValueError(
                f"{interface} surface {surface_name!r} endpoint {selector!r}: argument "
                f"{argument.name!r} is a file upload, which only an HTTP form can send. Leave the "
                f'endpoint out with extend={{{selector!r}: {{"enabled": False}}}}.'
            )


def _validate_factory(
    factory: Any, name: str, interface: str, surface_name: str, context: str
) -> Any:
    if not callable(factory):
        raise TypeError(
            f"{interface} surface {surface_name!r} endpoint {context!r} argument "
            f"{name!r} default_factory must be callable, not {type(factory).__name__}."
        )
    factory_call = getattr(factory, "__call__", None)
    if (
        inspect.iscoroutinefunction(factory)
        or inspect.isasyncgenfunction(factory)
        or inspect.isgeneratorfunction(factory)
        or inspect.iscoroutinefunction(factory_call)
        or inspect.isasyncgenfunction(factory_call)
        or inspect.isgeneratorfunction(factory_call)
    ):
        raise TypeError(
            f"{interface} surface {surface_name!r} endpoint {context!r} argument "
            f"{name!r} default_factory must be synchronous."
        )
    try:
        inspect.signature(factory).bind()
    except (TypeError, ValueError):
        raise TypeError(
            f"{interface} surface {surface_name!r} endpoint {context!r} argument "
            f"{name!r} default_factory must accept zero arguments."
        ) from None
    return factory


def _compile_validator(name: str, annotation: Any) -> TypeAdapter[Any] | None:
    if annotation is Any or annotation is _EMPTY:
        return None
    try:
        return TypeAdapter(annotation)
    except Exception:
        raise ValueError(f"Unsupported validator for argument {name!r}.") from None


def _validate_constant(
    name: str,
    validator: TypeAdapter[Any] | None,
    value: Any,
) -> Any:
    """Validate and snapshot a constant against the compiled contract."""

    if validator is not None:
        try:
            value = validator.validate_python(value)
        except Exception:
            raise ValueError(f"Invalid default for argument {name!r}.") from None
    return _snapshot_constant(value, name)
