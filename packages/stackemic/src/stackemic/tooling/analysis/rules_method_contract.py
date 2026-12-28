from __future__ import annotations

from typing import Literal

from stackemic.transport.routes import path_parameter_names

from .method_contracts import MethodContract
from .reconciled_types import ProjectAnalysis, ReconciledDocument
from .source_types import SourceMethod, SourceRange
from .types import StackemicDiagnostic


def check_method_contracts(
    context: ReconciledDocument | ProjectAnalysis,
    *,
    metadata_trusted: bool = True,
) -> list[StackemicDiagnostic]:
    del metadata_trusted
    document = context.document if isinstance(context, ProjectAnalysis) else context
    diagnostics: list[StackemicDiagnostic] = []
    for contract in document.method_contracts:
        source = contract.source
        if source is None:
            continue
        model_name = contract.model_name or source.model_name
        method_name = contract.method_name
        diagnostics.extend(_parameter_diagnostics(contract, model_name, method_name))
    return diagnostics


def _parameter_diagnostics(
    contract: MethodContract, model_name: str, method_name: str
) -> list[StackemicDiagnostic]:
    diagnostics: list[StackemicDiagnostic] = []
    source = contract.source
    if source is None:
        return diagnostics

    args = list(source.args)
    name_range = source.name_range or source.range
    self_message = (
        f"{method_name}() needs self as its first parameter: "
        "Stackemic passes the endpoint context there."
    )
    if not args:
        diagnostics.append(
            _diag(
                "STACKEMIC_ENDPOINT_SELF_REQUIRED",
                self_message,
                name_range,
                quick_fix="insert_self_parameter",
            )
        )
        return diagnostics

    first_param = contract.parameters[0] if contract.parameters else None
    if first_param is None or first_param.role != "self":
        diagnostics.append(
            _diag(
                "STACKEMIC_ENDPOINT_SELF_REQUIRED",
                self_message,
                name_range,
                quick_fix="insert_self_parameter",
            )
        )

    for index, param in enumerate(contract.parameters):
        if param.role == "self":
            continue
        if param.name == "cls":
            diagnostics.append(
                _diag(
                    "STACKEMIC_ENDPOINT_CLS_FORBIDDEN",
                    "Use of cls in endpoint signature is forbidden",
                    param.range,
                    quick_fix="remove_cls_parameter",
                )
            )
        if (
            param.field_backed
            and param.annotation_range is not None
            and param.annotation_matches_model is False
        ):
            diagnostics.append(
                _diag(
                    "STACKEMIC_FIELD_PARAM_TYPE_MISMATCH",
                    f"Field parameter '{param.name}' expected "
                    f"'{param.model_type or param.resolved_type or 'unresolved'}' but authored "
                    f"'{param.source_annotation or 'untyped'}'",
                    param.annotation_range,
                )
            )
        if param.role == "external" and param.requires_source_annotation:
            if param.source_annotation is None:
                diagnostics.append(
                    _diag(
                        "STACKEMIC_EXTERNAL_PARAM_TYPE_REQUIRED",
                        f"External parameter '{param.name}' requires an explicit type annotation",
                        param.range,
                        quick_fix="add_external_param_annotation",
                    )
                )
            elif param.resolved_type is None:
                diagnostics.append(
                    _diag(
                        "STACKEMIC_METHOD_EXTERNAL_PARAM_ANY_FORBIDDEN",
                        f"External parameter '{param.name}' cannot use Any",
                        param.annotation_range or param.range,
                    )
                )
    route_params = _route_params(contract)
    for name in sorted(route_params):
        if name not in args:
            diagnostics.append(
                _diag(
                    "STACKEMIC_ROUTE_PARAM_MISSING",
                    f"The path has {{{name}}}, but {method_name}() has no {name} parameter.",
                    _path_segment_range(source, name) or name_range,
                    quick_fix="add_route_parameter",
                )
            )
    if source.returns is None:
        diagnostics.append(
            _diag(
                "STACKEMIC_ENDPOINT_RETURN_TYPE_RECOMMENDED",
                f"{method_name}() has no return annotation. Annotate it so clients and "
                "hovers know the response.",
                name_range,
                severity="info",
            )
        )
    return diagnostics


def _path_segment_range(source: SourceMethod, name: str) -> SourceRange | None:
    """The `{name}` placeholder inside the route literal of the HTTP decorator."""
    for decorator in source.decorators:
        literal_range = decorator.route_range
        if literal_range is None or decorator.route is None:
            continue
        placeholder = decorator.route.find("{" + name)
        if placeholder < 0 or literal_range.start_line != literal_range.end_line:
            continue
        end = decorator.route.find("}", placeholder)
        start_col = literal_range.start_col + len(decorator.route[:placeholder].encode("utf-8"))
        width = len(decorator.route[placeholder : end + 1].encode("utf-8"))
        return SourceRange(
            path=literal_range.path,
            start_line=literal_range.start_line,
            start_col=start_col,
            end_line=literal_range.start_line,
            end_col=start_col + width,
        )
    return None


def _route_params(contract: MethodContract) -> set[str]:
    if contract.source is None:
        return set()
    route = (
        contract.metadata.path
        if contract.metadata is not None
        else _source_route_path(contract.source)
    )
    if not route:
        return set()
    return set(path_parameter_names(route))


def _source_route_path(source: SourceMethod) -> str | None:
    for decorator in source.decorators:
        if decorator.route:
            route = decorator.route.strip()
            if route.startswith(("'", '"')) and route.endswith(("'", '"')) and len(route) >= 2:
                return route[1:-1]
            return route
    return None


def _diag(
    code: str,
    message: str,
    range: SourceRange,
    *,
    severity: Literal["error", "warning", "info"] = "error",
    quick_fix: str | None = None,
) -> StackemicDiagnostic:
    return StackemicDiagnostic(
        code=code, message=message, severity=severity, range=range, quick_fix=quick_fix
    )
