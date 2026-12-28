"""Canonical method-contract DTOs for Stackemic endpoint analysis."""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Literal, TypeAlias

from stackemic.core.contracts.typing import (
    canonical_source_annotation,
    source_annotations_equivalent,
    source_field_request_annotation_compatible,
)
from stackemic.transport.routes import path_parameter_names

from .metadata_types import MetadataField, MetadataRoute
from .method_kinds import is_context_method
from .reconciled_types import ReconciledDocument, ReconciledEndpoint, ReconciledModel
from .source_types import SourceField, SourceMethod, SourceRange

MethodParameterTypeSource: TypeAlias = Literal[
    "endpoint_context",
    "source_field",
    "metadata_field",
    "source_annotation",
    "metadata_route",
    "unknown",
]


@dataclass(frozen=True)
class MethodParameterContract:
    name: str
    role: Literal["self", "field", "external", "route"]
    source_annotation: str | None
    resolved_type: str | None
    type_source: MethodParameterTypeSource
    range: SourceRange
    annotation_range: SourceRange | None
    requires_source_annotation: bool
    field_backed: bool = False
    annotation_matches_model: bool | None = None
    model_type: str | None = None


@dataclass(frozen=True)
class MethodContract:
    model_name: str
    method_name: str
    route_id: str | None
    source: SourceMethod | None
    metadata: MetadataRoute | None
    parameters: tuple[MethodParameterContract, ...]
    return_annotation: str | None


def build_method_contracts(document: ReconciledDocument) -> tuple[MethodContract, ...]:
    contracts: list[MethodContract] = []
    models_by_name = {model.metadata_name: model for model in document.models}

    for endpoint in document.endpoints:
        if endpoint.source is None or not is_context_method(endpoint.source):
            continue
        contract = contract_for_endpoint(
            document, endpoint, models_by_name.get(endpoint.model_name or "")
        )
        if contract is not None:
            contracts.append(contract)
    return tuple(contracts)


def contract_for_endpoint(
    document: ReconciledDocument,
    endpoint: ReconciledEndpoint,
    model: ReconciledModel | None = None,
) -> MethodContract | None:
    source = endpoint.source
    if source is None:
        return None

    fields = _endpoint_field_index(document, model)
    aliases = _annotation_aliases(document)
    route_path = (
        endpoint.metadata.path if endpoint.metadata is not None else _source_route_path(source)
    )
    route_params = _route_params(route_path)
    parameters: list[MethodParameterContract] = []
    for index, name in enumerate(source.args):
        annotation = (
            source.arg_annotations[index][1] if index < len(source.arg_annotations) else None
        )
        arg_range = source.arg_ranges[index] if index < len(source.arg_ranges) else source.range
        annotation_range = (
            source.annotation_ranges[index] if index < len(source.annotation_ranges) else None
        )
        default = source.arg_defaults[index][1] if index < len(source.arg_defaults) else None

        if index == 0 and name == "self":
            parameters.append(
                MethodParameterContract(
                    name=name,
                    role="self",
                    source_annotation=None,
                    resolved_type="EndpointContext",
                    type_source="endpoint_context",
                    range=arg_range,
                    annotation_range=None,
                    requires_source_annotation=False,
                )
            )
            continue

        field = fields.get(name)
        if (
            field is not None
            and not field.authoritative
            and _field_annotation_match(field, annotation, default=default, aliases=aliases)
            is False
        ):
            # A composed sibling's field never overrides an explicit
            # annotation: the parameter is not field-backed.
            field = None
        if name in route_params:
            model_type, type_source = _resolved_field_type(field, aliases=aliases)
            resolved_type = _resolved_request_type(
                model_type,
                annotation,
                default=default,
                aliases=aliases,
            )
            route_type_source: MethodParameterTypeSource = type_source
            if resolved_type is None:
                resolved_type = _normalize_annotation(annotation, aliases=aliases)
                route_type_source = (
                    "source_annotation" if resolved_type is not None else "metadata_route"
                )
            parameters.append(
                MethodParameterContract(
                    name=name,
                    role="route",
                    source_annotation=annotation,
                    resolved_type=resolved_type,
                    type_source=route_type_source,
                    range=arg_range,
                    annotation_range=annotation_range,
                    requires_source_annotation=False,
                    field_backed=field is not None,
                    annotation_matches_model=_field_annotation_match(
                        field,
                        annotation,
                        default=default,
                        aliases=aliases,
                    ),
                    model_type=model_type,
                )
            )
            continue

        if field is not None:
            model_type, type_source = _resolved_field_type(field, aliases=aliases)
            resolved_type = _resolved_request_type(
                model_type,
                annotation,
                default=default,
                aliases=aliases,
            )
            parameters.append(
                MethodParameterContract(
                    name=name,
                    role="field",
                    source_annotation=annotation,
                    resolved_type=resolved_type,
                    type_source=type_source,
                    range=arg_range,
                    annotation_range=annotation_range,
                    requires_source_annotation=False,
                    field_backed=True,
                    annotation_matches_model=_field_annotation_match(
                        field,
                        annotation,
                        default=default,
                        aliases=aliases,
                    ),
                    model_type=model_type,
                )
            )
            continue

        normalized_annotation = _normalize_annotation(annotation, aliases=aliases)
        parameters.append(
            MethodParameterContract(
                name=name,
                role="external",
                source_annotation=annotation,
                resolved_type=normalized_annotation,
                type_source="source_annotation" if normalized_annotation is not None else "unknown",
                range=arg_range,
                annotation_range=annotation_range,
                requires_source_annotation=True,
            )
        )

    return MethodContract(
        model_name=endpoint.model_name or (model.metadata_name if model is not None else ""),
        method_name=source.name,
        route_id=endpoint.metadata_id,
        source=source,
        metadata=endpoint.metadata,
        parameters=tuple(parameters),
        return_annotation=_normalize_annotation(source.returns, aliases=aliases),
    )


def contract_for_position(
    document: ReconciledDocument, line: int, character: int
) -> MethodContract | None:
    del character
    for endpoint in document.endpoints:
        source = endpoint.source
        if source is None:
            continue
        if source.range.start_line <= line <= source.range.end_line:
            return contract_for_endpoint(document, endpoint)
    return None


def _field_index(model: ReconciledModel | None) -> dict[str, _FieldContract]:
    if model is None:
        return {}
    fields: dict[str, _FieldContract] = {}
    for field in model.fields:
        if field.source is None and field.metadata is None:
            continue
        name = field.metadata_key or (field.source.name if field.source is not None else "")
        if not name:
            continue
        fields[name] = _FieldContract(source=field.source, metadata=field.metadata)
    return fields


def _endpoint_field_index(
    document: ReconciledDocument,
    model: ReconciledModel | None,
) -> dict[str, _FieldContract]:
    fields = _field_index(model)
    source = model.source if model is not None else None
    if source is None or not source.is_stack_surface:
        return fields

    models_by_name: dict[str, ReconciledModel] = {}
    for candidate in document.models:
        models_by_name.setdefault(candidate.metadata_name, candidate)
        if candidate.source is not None:
            models_by_name.setdefault(candidate.source.name, candidate)

    metadata_models = tuple(document.metadata.models.values()) if document.metadata else ()
    # The first composed model is the primary model; its fields stay
    # authoritative. Later composed models are siblings.
    for index, composed_name in enumerate(source.composed_models):
        authoritative = index == 0
        simple_name = composed_name.rsplit(".", 1)[-1]
        composed_model = models_by_name.get(composed_name) or models_by_name.get(simple_name)
        if composed_model is not None:
            for name, field in _field_index(composed_model).items():
                fields.setdefault(name, replace(field, authoritative=authoritative))
            continue

        metadata_model = next(
            (item for item in metadata_models if item.name == simple_name),
            None,
        )
        if metadata_model is not None:
            for metadata_field in metadata_model.fields:
                fields.setdefault(
                    metadata_field.name,
                    _FieldContract(
                        source=None, metadata=metadata_field, authoritative=authoritative
                    ),
                )

    return fields


@dataclass(frozen=True)
class _FieldContract:
    source: SourceField | None
    metadata: MetadataField | None
    authoritative: bool = True


def _normalize_annotation(
    value: str | None,
    *,
    aliases: dict[str, str] | None = None,
    allow_any: bool = False,
) -> str | None:
    if value is None:
        return None
    normalized = value.strip()
    if not normalized:
        return None
    canonical = canonical_source_annotation(normalized, aliases=aliases)
    if canonical.kind == "any" and not allow_any:
        return None
    return canonical.render()


def _annotation_aliases(document: ReconciledDocument) -> dict[str, str]:
    aliases: dict[str, str] = {}
    for imported in document.source.imports:
        target = f"{imported.module}.{imported.name}" if imported.name else imported.module
        aliases[imported.local_name] = target
    aliases.update(dict(document.source.annotation_aliases))
    return aliases


def _resolved_field_type(
    field: _FieldContract | None,
    *,
    aliases: dict[str, str],
) -> tuple[str | None, Literal["source_field", "metadata_field", "unknown"]]:
    if field is None:
        return None, "unknown"
    source_type = _normalize_annotation(
        field.source.annotation if field.source is not None else None,
        aliases=aliases,
        allow_any=True,
    )
    if source_type is not None:
        return source_type, "source_field"
    metadata_type = _normalize_annotation(
        field.metadata.type if field.metadata is not None else None,
        aliases=aliases,
        allow_any=True,
    )
    if metadata_type is not None:
        return metadata_type, "metadata_field"
    return None, "unknown"


def _field_annotation_match(
    field: _FieldContract | None,
    authored: str | None,
    *,
    default: str | None,
    aliases: dict[str, str],
) -> bool | None:
    if field is None or authored is None:
        return None
    expected, _ = _resolved_field_type(field, aliases=aliases)
    if expected is None:
        return None
    return source_field_request_annotation_compatible(
        expected,
        authored,
        default=default,
        aliases=aliases,
    )


def _resolved_request_type(
    model_type: str | None,
    authored: str | None,
    *,
    default: str | None,
    aliases: dict[str, str],
) -> str | None:
    if model_type is None or authored is None:
        return model_type
    if source_annotations_equivalent(model_type, authored, aliases=aliases):
        return model_type
    if source_field_request_annotation_compatible(
        model_type,
        authored,
        default=default,
        aliases=aliases,
    ):
        return _normalize_annotation(authored, aliases=aliases)
    return model_type


def _source_route_path(source: SourceMethod) -> str | None:
    for decorator in source.decorators:
        if decorator.route:
            route = decorator.route.strip()
            if route.startswith(("'", '"')) and route.endswith(("'", '"')) and len(route) >= 2:
                return route[1:-1]
            return route
    return None


def _route_params(route_path: str | None) -> set[str]:
    return set(path_parameter_names(route_path))


__all__ = [
    "MethodContract",
    "MethodParameterContract",
    "build_method_contracts",
    "contract_for_endpoint",
    "contract_for_position",
]
