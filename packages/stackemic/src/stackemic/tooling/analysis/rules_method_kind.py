"""Source-only checks for the kind of each authored model method."""

from stackemic.core.models.decorators import HTTP_DECORATOR_OPTION_NAMES
from stackemic.core.models.watch_targets import compile_glob
from stackemic.files.paths import relative_parts

from .method_kinds import HTTP_DECORATORS, ROOT_VERBS, kind_decorators
from .source_types import (
    SourceDecorator,
    SourceIndex,
    SourceMethod,
    SourceRange,
    SourceWatchTarget,
)
from .types import StackemicDiagnostic

ALLOWED_DECORATOR_OPTIONS = {
    "job": frozenset({"schedule", "queue", "max_running", "requirements", "routing"}),
    "network": frozenset({"name", "permission", "scope", "ttl_seconds"}),
}


def check_method_kinds(source: SourceIndex) -> list[StackemicDiagnostic]:
    diagnostics = []
    for model in source.models:
        for method in model.methods:
            diagnostics.extend(_check_method(model.name, method))
    return diagnostics


def _check_method(model_name: str, method: SourceMethod) -> list[StackemicDiagnostic]:
    owner = f"{model_name}.{method.name}"
    kinds = kind_decorators(method)
    http = any(decorator.name in HTTP_DECORATORS for decorator in method.decorators)
    diagnostics = []
    if method.name in ROOT_VERBS and kinds:
        diagnostics.append(
            _error(
                "STACKEMIC_RESERVED_ROUTE_NAME",
                f"{owner} is a reserved route name; use an HTTP decorator or no decorator.",
                kinds[0].range or method.range,
            )
        )
    elif len(kinds) + int(http) > 1:
        conflict_range = kinds[0].range if http else kinds[1].range
        diagnostics.append(
            _error(
                "STACKEMIC_METHOD_KIND_CONFLICT",
                f"{owner} must be exactly one of HTTP, watch, job, or network.",
                conflict_range or method.range,
            )
        )
    for decorator in kinds:
        decorator_range = decorator.range or method.range
        if decorator.name == "watch" and not decorator.args and not decorator.kwargs:
            diagnostics.append(
                _error(
                    "STACKEMIC_WATCH_PATH_REQUIRED",
                    "@watch needs a path: @watch('config/feed.json').",
                    decorator_range,
                )
            )
        if decorator.name == "watch":
            diagnostics.extend(_check_watch_folders(decorator))
        allowed = ALLOWED_DECORATOR_OPTIONS.get(decorator.name)
        if allowed is None:
            continue
        for option in decorator.option_ranges:
            if option.name not in allowed:
                diagnostics.append(
                    _error(
                        "STACKEMIC_DECORATOR_OPTION_UNKNOWN",
                        f"@{decorator.name} has no option '{option.name}'. "
                        f"Options: {', '.join(sorted(allowed))}.",
                        option.range,
                    )
                )
    for decorator in method.decorators:
        if decorator.name not in HTTP_DECORATORS:
            continue
        for option in decorator.option_ranges:
            if option.name in HTTP_DECORATOR_OPTION_NAMES:
                continue
            hint = (
                f" Pass the path first: @{decorator.name}({option.source_text})."
                if option.name == "route" and option.source_text
                else ""
            )
            diagnostics.append(
                _error(
                    "STACKEMIC_DECORATOR_OPTION_UNKNOWN",
                    f"{decorator.name} has no option `{option.name}`.{hint} "
                    f"Options: {', '.join(sorted(HTTP_DECORATOR_OPTION_NAMES))}.",
                    SourceRange(
                        path=option.range.path,
                        start_line=option.range.start_line,
                        start_col=option.range.start_col,
                        end_line=option.range.start_line,
                        end_col=option.range.start_col + len(option.name),
                    ),
                )
            )
    if any(decorator.name == "watch" for decorator in kinds) and len(method.args) != 1:
        parameter_range = method.arg_ranges[1] if len(method.arg_ranges) > 1 else method.range
        diagnostics.append(
            _error(
                "STACKEMIC_WATCH_PARAMETERS",
                "@watch needs a method without parameters besides self.",
                parameter_range,
            )
        )
    return diagnostics


def _check_watch_folders(decorator: SourceDecorator) -> list[StackemicDiagnostic]:
    """Folder path and glob errors, and folders of one @watch that share files."""
    diagnostics: list[StackemicDiagnostic] = []
    literal: list[tuple[SourceWatchTarget, str, tuple[str, ...]]] = []
    for target in decorator.watch_targets:
        if target.kind != "folder":
            continue
        parts: tuple[str, ...] | None = None
        if target.path is not None:
            try:
                parts = relative_parts(target.path, allow_empty=True)
            except ValueError as error:
                diagnostics.append(
                    _error(
                        "STACKEMIC_WATCH_FOLDER_PATH", str(error), target.path_range or target.range
                    )
                )
        globs = (
            *zip(target.include or (), target.include_ranges, strict=False),
            *zip(target.exclude or (), target.exclude_ranges, strict=False),
        )
        for glob, glob_range in globs:
            try:
                compile_glob(glob)
            except ValueError as error:
                diagnostics.append(_error("STACKEMIC_WATCH_FOLDER_GLOB", str(error), glob_range))
        if parts is not None and target.location is not None:
            literal.append((target, target.location, parts))
    for index, (first, first_location, first_parts) in enumerate(literal):
        for second, second_location, second_parts in literal[index + 1 :]:
            if first_location != second_location:
                continue
            shorter = min(len(first_parts), len(second_parts))
            if first_parts[:shorter] != second_parts[:shorter]:
                continue
            if len(first_parts) != len(second_parts):
                parent = first if len(first_parts) == shorter else second
                if parent.recursive is not True:
                    continue
            diagnostics.append(
                StackemicDiagnostic(
                    code="STACKEMIC_WATCH_FOLDER_OVERLAP",
                    message=(
                        f"Folder watchers overlap: {'/'.join(first_parts) or '.'} "
                        f"and {'/'.join(second_parts) or '.'}"
                    ),
                    severity="warning",
                    range=second.range,
                )
            )
    return diagnostics


def _error(code: str, message: str, range: SourceRange) -> StackemicDiagnostic:
    return StackemicDiagnostic(code=code, message=message, severity="error", range=range)
