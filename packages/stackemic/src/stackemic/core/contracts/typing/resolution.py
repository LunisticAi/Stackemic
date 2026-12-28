"""Endpoint signature resolution and request annotation guards."""

from __future__ import annotations

import inspect
from typing import Any, Callable, Mapping, NamedTuple, Type, get_origin, get_type_hints

from ..config import TypeInfo
from ..docs import normalize_docstring, parse_endpoint_parameter_docs
from ..field_docs import (
    annotation_description,
    annotation_field_descriptions,
    column_description,
    normalized_description,
)
from .common import AnnotationResolutionError, UnresolvedReturnAnnotation, unwrap_field_annotation
from .runtime import (
    annotations_equivalent,
    field_request_annotation_compatible,
    render_annotation,
)


class ModelFieldBinding(NamedTuple):
    """One winning endpoint-visible model-field ownership decision.

    Retains the winning owner, the canonical annotation, and the canonical
    field description so parameter types and field documentation resolve from
    one ownership traversal. ``authoritative`` is true for fields of the stack
    subclass and its primary model: an explicit parameter annotation must match
    them. Fields of other composed models only type unannotated or compatible
    parameters.
    """

    name: str
    annotation: Any
    owner: Type[Any]
    description: str | None
    authoritative: bool


def endpoint_type_info(owner: Type[Any], method: Any) -> TypeInfo:
    """Resolve an endpoint signature with model fields as its sole field-type authority."""
    try:
        annotation_source = inspect.unwrap(method)
        signature = inspect.signature(annotation_source)
    except (TypeError, ValueError) as exc:
        raise AnnotationResolutionError(
            f"{owner.__name__}.{getattr(method, '__name__', '<endpoint>')} "
            "has an unsupported endpoint signature."
        ) from exc

    globalns, localns = _annotation_namespaces(annotation_source, owner)
    bindings = model_field_bindings(owner)
    authored_parameter_docs = _endpoint_parameter_docs(annotation_source)
    parameters: dict[str, Any] = {}
    parameter_descriptions: dict[str, str] = {}
    for name, parameter in signature.parameters.items():
        if name in {"self", "cls"} or parameter.kind in {
            inspect.Parameter.VAR_POSITIONAL,
            inspect.Parameter.VAR_KEYWORD,
        }:
            continue
        authored = parameter.annotation
        binding = bindings.get(name)
        if (
            binding is not None
            and not binding.authoritative
            and authored is not inspect.Parameter.empty
            and not field_request_annotation_compatible(
                unwrap_field_annotation(binding.annotation),
                _resolve_or_keep_annotation(authored, globalns=globalns, localns=localns),
                default=parameter.default,
            )
        ):
            # A composed sibling's field never overrides an explicit
            # annotation: the parameter is an external argument.
            binding = None
        expected = binding.annotation if binding is not None else inspect.Parameter.empty
        authored_description: str | None = None
        if expected is not inspect.Parameter.empty:
            expected = unwrap_field_annotation(expected)
            effective = expected
            if authored is not inspect.Parameter.empty:
                try:
                    assertion = _resolve_annotation(
                        authored,
                        globalns=globalns,
                        localns=localns,
                    )
                except Exception:
                    assertion = authored
                if not field_request_annotation_compatible(
                    expected,
                    assertion,
                    default=parameter.default,
                ):
                    raise TypeError(
                        f"FIELD_PARAM_TYPE_MISMATCH: {owner.__name__}."
                        f"{annotation_source.__name__} parameter '{name}' asserts "
                        f"'{render_annotation(assertion)}', but model field '{name}' "
                        f"resolves to '{render_annotation(expected)}'."
                    )
                if not annotations_equivalent(expected, assertion):
                    effective = assertion
                authored_description = annotation_description(assertion)
            parameters[name] = effective
        elif authored is inspect.Parameter.empty:
            parameters[name] = Any
        else:
            try:
                effective = _resolve_annotation(
                    authored,
                    globalns=globalns,
                    localns=localns,
                )
            except Exception:
                effective = authored
            parameters[name] = effective
            authored_description = annotation_description(effective)
        description = normalized_description(authored_parameter_docs.get(name))
        if description is None:
            description = authored_description
        if description is None and binding is not None:
            description = binding.description
        if description is not None:
            parameter_descriptions[name] = description

    raw_return = signature.return_annotation
    if raw_return is inspect.Signature.empty:
        return_annotation: Any | None = None
    else:
        try:
            return_annotation = _resolve_annotation(
                raw_return,
                globalns=globalns,
                localns=localns,
            )
        except Exception as exc:
            return_annotation = UnresolvedReturnAnnotation(
                expression=raw_return,
                error=f"{type(exc).__name__}: {exc}",
            )
    return TypeInfo(
        parameters=parameters,
        return_type=return_annotation,
        parameter_descriptions=parameter_descriptions,
    )


def model_field_bindings(owner: Type[Any]) -> dict[str, ModelFieldBinding]:
    """Collect endpoint-visible field bindings in deterministic stack ownership order.

    Each binding retains the winning owner, the canonical annotation, and the
    canonical field description, so endpoint types and field descriptions
    resolve from one ownership decision with first-owner wins semantics.
    """
    bindings: dict[str, ModelFieldBinding] = {}
    for candidate, authoritative in _model_field_candidates(owner):
        for name, binding in _candidate_field_bindings(candidate, authoritative).items():
            bindings.setdefault(name, binding)
    return bindings


def model_field_annotations(owner: Type[Any]) -> dict[str, Any]:
    """Collect endpoint-visible fields in deterministic stack ownership order."""
    return {name: binding.annotation for name, binding in model_field_bindings(owner).items()}


def _model_field_candidates(owner: Type[Any]) -> list[tuple[Type[Any], bool]]:
    """Return field owners in precedence order with their type authority.

    The stack subclass and its primary model are authoritative. Additional
    models, Constellations, and factory models are composed siblings.
    """
    candidates: list[Type[Any]] = [owner]
    factory_models = tuple(getattr(owner, "_factory_models", ()) or ())
    primary_getter = getattr(owner, "get_primary_basemodel", None)
    if callable(primary_getter):
        primary = primary_getter()
    else:
        # A Constellation_factory class names its primary model first.
        primary = factory_models[0] if factory_models else None
    if isinstance(primary, type) and primary not in candidates:
        candidates.append(primary)
    authoritative_count = len(candidates)
    models_getter = getattr(owner, "get_models", None)
    if callable(models_getter):
        for model in tuple(models_getter() or ()):
            if isinstance(model, type) and model not in candidates:
                candidates.append(model)
    for model in factory_models:
        if isinstance(model, type) and model not in candidates:
            candidates.append(model)
    return [(candidate, index < authoritative_count) for index, candidate in enumerate(candidates)]


def _candidate_field_bindings(
    candidate: Type[Any], authoritative: bool
) -> dict[str, ModelFieldBinding]:
    """Resolve one candidate's endpoint-visible bindings with canonical descriptions."""
    raw_fields = getattr(candidate, "__fields__", {}) or {}
    table = getattr(candidate, "__table__", None)
    columns = getattr(table, "columns", ()) if table is not None else ()
    columns_by_name = {
        str(getattr(column, "key", None) or getattr(column, "name", "")): column
        for column in columns
        if str(getattr(column, "key", None) or getattr(column, "name", ""))
    }
    annotation_descriptions: dict[str, str] | None = None

    def binding_description(
        name: str,
        column: Any,
        fields_description: str | None,
    ) -> str | None:
        nonlocal annotation_descriptions
        description = column_description(column)
        if description is None:
            description = fields_description
        if description is None:
            if annotation_descriptions is None:
                annotation_descriptions = annotation_field_descriptions(candidate)
            description = annotation_descriptions.get(name)
        return description

    bindings: dict[str, ModelFieldBinding] = {}
    if isinstance(raw_fields, Mapping):
        for name, raw_field in raw_fields.items():
            if isinstance(raw_field, Mapping):
                annotation = raw_field.get("python_type")
                fields_description = normalized_description(raw_field.get("description"))
            else:
                annotation = getattr(raw_field, "python_type", None)
                fields_description = normalized_description(getattr(raw_field, "description", None))
            if annotation is None:
                continue
            key = str(name)
            bindings[key] = ModelFieldBinding(
                name=key,
                annotation=annotation,
                owner=candidate,
                description=binding_description(key, columns_by_name.get(key), fields_description),
                authoritative=authoritative,
            )

    raw_annotations = dict(vars(candidate).get("__annotations__", {}) or {})
    try:
        resolved_annotations = get_type_hints(candidate, include_extras=True)
    except (AttributeError, NameError, TypeError):
        resolved_annotations = raw_annotations
    for key, column in columns_by_name.items():
        if key in bindings:
            continue
        annotation = resolved_annotations.get(key, raw_annotations.get(key))
        if annotation is None:
            continue
        bindings[key] = ModelFieldBinding(
            name=key,
            annotation=annotation,
            owner=candidate,
            description=binding_description(key, column, None),
            authoritative=authoritative,
        )
    return bindings


def _endpoint_parameter_docs(method: Callable[..., Any]) -> dict[str, str]:
    """Resolve endpoint-authored parameter docs.

    Explicit decorator ``doc.parameters`` entries win over parsed ``Args:``
    prose, mirroring the central ``merge_endpoint_doc`` merge.
    """
    authored: dict[str, str] = {}
    docstring_text = inspect.getdoc(method)
    if docstring_text:
        parsed, _ = parse_endpoint_parameter_docs(normalize_docstring(docstring_text), method)
        authored.update(parsed)
    authored.update(_decorated_parameter_docs(method))
    return authored


def _decorated_parameter_docs(method: Callable[..., Any]) -> dict[str, str]:
    """Read explicit ``doc.parameters`` entries from attached endpoint metadata."""
    metadata = getattr(method, "_http_metadata", None)
    payload = metadata.get("doc") if isinstance(metadata, Mapping) else None
    parameters = payload.get("parameters") if isinstance(payload, Mapping) else None
    if not isinstance(parameters, Mapping):
        return {}
    return {
        str(name): prose
        for name, prose in parameters.items()
        if isinstance(name, str) and isinstance(prose, str)
    }


def _annotation_namespaces(
    method: Callable[..., Any],
    owner: type[Any],
) -> tuple[dict[str, Any], dict[str, Any]]:
    globalns = dict(getattr(method, "__globals__", {}) or {})
    localns: dict[str, Any] = {}
    try:
        closure = inspect.getclosurevars(method)
    except (TypeError, ValueError):
        pass
    else:
        globalns.update(closure.globals)
        localns.update(closure.nonlocals)
    for base in reversed(owner.__mro__):
        localns.update(
            {
                name: value
                for name, value in vars(base).items()
                if _is_annotation_namespace_value(value)
            }
        )
        localns[base.__name__] = base
    return globalns, localns


def _is_annotation_namespace_value(value: Any) -> bool:
    if isinstance(value, type) or get_origin(value) is not None:
        return True
    if type(value).__module__ in {"typing", "typing_extensions"}:
        return True
    if isinstance(value, (classmethod, staticmethod, property)):
        return False
    return not callable(value)


def _resolve_or_keep_annotation(
    annotation: Any,
    *,
    globalns: Mapping[str, Any],
    localns: Mapping[str, Any],
) -> Any:
    try:
        return _resolve_annotation(annotation, globalns=globalns, localns=localns)
    except Exception:
        return annotation


def _resolve_annotation(
    annotation: Any,
    *,
    globalns: Mapping[str, Any],
    localns: Mapping[str, Any],
) -> Any:
    def annotation_probe() -> None:
        return None

    annotation_probe.__annotations__ = {"value": annotation}
    return get_type_hints(
        annotation_probe,
        globalns=dict(globalns),
        localns=dict(localns),
        include_extras=True,
    )["value"]


def require_resolved_request_annotation(
    annotation: Any,
    *,
    parameter_name: str | None = None,
) -> Any:
    """Return a concrete request type or fail closed before runtime coercion."""

    resolved = unwrap_field_annotation(annotation)
    if (
        resolved is None
        or isinstance(resolved, str)
        or isinstance(resolved, UnresolvedReturnAnnotation)
    ):
        label = f" for '{parameter_name}'" if parameter_name else ""
        raise AnnotationResolutionError(
            f"Unsupported unresolved request annotation{label}: {resolved!r}."
        )
    return resolved
