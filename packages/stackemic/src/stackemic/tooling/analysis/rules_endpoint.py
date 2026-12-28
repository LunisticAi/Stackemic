from __future__ import annotations

from typing import Literal

from .metadata_types import MetadataRoute
from .reconciled_types import ProjectAnalysis, ReconciledDocument
from .routes import resolve_authored_route
from .source_index import VERB_NAMES
from .source_types import (
    SourceDecoratorOption,
    SourceIndex,
    SourceMethod,
    SourceModel,
    SourceRange,
)
from .types import StackemicDiagnostic

_HTTP_VERBS = frozenset({"GET", "POST", "PUT", "PATCH", "DELETE"})


def check_endpoint_signatures(
    context: ReconciledDocument | ProjectAnalysis,
) -> list[StackemicDiagnostic]:
    diagnostics: list[StackemicDiagnostic] = []
    source = _source_index(context)
    document = _document(context)
    available_operation_ids = _extract_client_operation_ids(document)

    for model in source.models:
        for method in model.methods:
            if not _is_endpoint(method):
                continue
            endpoint_metadata = _find_endpoint_metadata(document, model.name, method.name)
            diagnostics.extend(
                _metadata_endpoint_diagnostics(
                    model,
                    method,
                    endpoint_metadata,
                    available_operation_ids,
                )
            )
    return diagnostics


def _source_index(context: ReconciledDocument | ProjectAnalysis) -> SourceIndex:
    return context.source if isinstance(context, ProjectAnalysis) else context.source


def _document(context: ReconciledDocument | ProjectAnalysis) -> ReconciledDocument:
    if isinstance(context, ReconciledDocument):
        return context
    return context.document


def _find_endpoint_metadata(
    document: ReconciledDocument,
    model_name: str,
    method_name: str,
) -> MetadataRoute | None:
    for endpoint in document.endpoints:
        if (
            endpoint.model_name == model_name
            and endpoint.method_name == method_name
            and endpoint.metadata is not None
        ):
            return endpoint.metadata

    return None


def _metadata_endpoint_diagnostics(
    source_model: SourceModel,
    method: SourceMethod,
    metadata_route: MetadataRoute | None,
    client_operation_ids: set[str] | None,
) -> list[StackemicDiagnostic]:
    diagnostics: list[StackemicDiagnostic] = []

    if metadata_route is None:
        diagnostics.append(
            _diag(
                "STACKEMIC_ROUTE_MISSING_IN_METADATA",
                f"The app has no route for {source_model.name}.{method.name}(). Save to reload "
                f"the graph; if it stays, check that {source_model.name} is in stacks=[...] "
                "and imports without errors.",
                _method_range(method),
            )
        )
        return diagnostics

    expected_methods = _source_http_methods(method)
    if (
        expected_methods
        and metadata_route.http_method
        and metadata_route.http_method.upper() not in expected_methods
    ):
        diagnostics.append(
            _diag(
                "STACKEMIC_ROUTE_METHOD_MISMATCH",
                (
                    f"The app serves {method.name}() with {metadata_route.http_method.upper()}, "
                    f"but the source says {', '.join(sorted(expected_methods))}. "
                    "Save to reload the graph."
                ),
                _method_range(method),
            )
        )

    route_path = resolve_authored_route(method)
    if metadata_route.authored_route is not None:
        metadata_path = metadata_route.authored_route
        path_matches = route_path == metadata_path
    else:
        # Runtime config routes carry only the full path, such as
        # `/api/items/create` for the authored route `create`.
        metadata_path = metadata_route.path
        authored = route_path.strip("/")
        path_matches = not authored or metadata_path.rstrip("/").endswith(f"/{authored}")
    if not path_matches:
        diagnostics.append(
            _diag(
                "STACKEMIC_ROUTE_PATH_MISMATCH",
                (
                    f"The app serves {method.name}() at "
                    f"{metadata_route.http_method.upper()} {metadata_path}, but the source says "
                    f"{route_path}. Save to reload the graph; if it stays, check the decorator."
                ),
                _method_range(method),
            )
        )

    source_options = {option.name: option.value for option in _decorator_options(method)}
    for option_name, source_value in source_options.items():
        if option_name in {"policies", "health"}:
            continue
        # The graph records only some options. It holds `auth=False`, for example, as a
        # policy. An option that it does not record gives nothing to compare.
        if option_name not in metadata_route.options:
            continue
        metadata_value = metadata_route.options[option_name]
        if _normalize_option_value(source_value) != _normalize_option_value(metadata_value):
            diagnostics.append(
                _diag(
                    "STACKEMIC_ROUTE_OPTION_MISMATCH",
                    f"The app has a different {option_name} for {method.name}() than the source. "
                    "Save to reload the graph.",
                    _method_range(method),
                )
            )

    source_policies = source_options.get("policies")
    metadata_policies = metadata_route.options.get("policies")
    if (
        source_policies is not None
        and metadata_policies is not None
        and _normalize_option_value(source_policies) != _normalize_option_value(metadata_policies)
    ):
        diagnostics.append(
            _diag(
                "STACKEMIC_ROUTE_POLICY_MISMATCH",
                f"The app applies other policies to {method.name}() than the source declares. "
                "Save to reload the graph.",
                _method_range(method),
            )
        )

    source_health = source_options.get("health")
    metadata_health = metadata_route.options.get("health")
    if (
        source_health is not None
        and metadata_health is not None
        and _normalize_option_value(source_health) != _normalize_option_value(metadata_health)
    ):
        diagnostics.append(
            _diag(
                "STACKEMIC_ROUTE_HEALTH_MISMATCH",
                f"The app reports another health setting for {method.name}() than the source. "
                "Save to reload the graph.",
                _method_range(method),
            )
        )

    if (
        client_operation_ids is not None
        and metadata_route.id
        and metadata_route.id not in client_operation_ids
    ):
        diagnostics.append(
            _diag(
                "STACKEMIC_ROUTE_CLIENT_OPERATION_MISSING",
                f"The generated client has no operation for "
                f"{metadata_route.http_method.upper()} {metadata_route.path}. Regenerate the client.",
                _method_range(method),
            )
        )

    return diagnostics


def _extract_client_operation_ids(document: ReconciledDocument) -> set[str] | None:
    metadata = document.metadata
    if metadata is None:
        return None

    client_payload = metadata.artifacts.client
    if not isinstance(client_payload, dict):
        return None

    operations = client_payload.get("operations")
    operation_ids: set[str] = set()

    if isinstance(operations, dict):
        operation_ids.update(str(key) for key in operations.keys())
        for value in operations.values():
            if isinstance(value, dict) and isinstance(value.get("id"), str):
                operation_ids.add(str(value.get("id")))
            if isinstance(value, str):
                operation_ids.add(value)
            if isinstance(value, list):
                operation_ids.update(str(item) for item in value if isinstance(item, str))

    return operation_ids or None


def _is_endpoint(method: SourceMethod) -> bool:
    if method.name in VERB_NAMES:
        return True
    return any(
        dec.name.upper() in {"GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "TRACE"}
        for dec in method.decorators
    )


def _method_route(method: SourceMethod) -> str:
    from .routes import resolve_route_from_method

    return resolve_route_from_method(method)


def _source_http_methods(method: SourceMethod) -> set[str]:
    method_names: set[str] = {name.upper() for name in VERB_NAMES}
    source_methods: set[str] = set(method_names if method.name in VERB_NAMES else ())
    for decorator in method.decorators:
        upper_name = decorator.name.upper()
        if upper_name in {"GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "TRACE"}:
            source_methods.add(upper_name)
    return source_methods


def _decorator_options(method: SourceMethod) -> list[SourceDecoratorOption]:
    options: list[SourceDecoratorOption] = []
    for dec in method.decorators:
        options.extend([opt for opt in dec.option_ranges])
    return options


def _normalize_option_value(value: object | None) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value).lower()


def _diag(
    code: str, message: str, arg_range: SourceRange, quick_fix: str | None = None
) -> StackemicDiagnostic:
    severity: Literal["error", "info"] = (
        "info" if code == "STACKEMIC_ENDPOINT_RETURN_TYPE_RECOMMENDED" else "error"
    )
    return StackemicDiagnostic(
        code=code, message=message, severity=severity, range=arg_range, quick_fix=quick_fix
    )


def _arg_range(method: SourceMethod, arg_index: int) -> SourceRange:
    if 0 <= arg_index < len(method.arg_ranges):
        return method.arg_ranges[arg_index]
    return method.range


def _annotation_range(method: SourceMethod, arg_index: int) -> SourceRange | None:
    if 0 <= arg_index < len(method.annotation_ranges):
        return method.annotation_ranges[arg_index]
    return None


def _method_range(method: SourceMethod) -> SourceRange:
    """The HTTP decorator name, or the method name: never the whole body."""
    for decorator in method.decorators:
        if decorator.name.upper() in _HTTP_VERBS and decorator.name_range is not None:
            return decorator.name_range
    return method.name_range or method.range
