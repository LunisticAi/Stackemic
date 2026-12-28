from __future__ import annotations

from .diagnostic_policy import POLICY
from .source_types import SourceDecorator, SourceDecoratorOption
from .types import CodeAction, SourceIndex, SourceMethod, SourceRange, StackemicDiagnostic, TextEdit


def code_actions_for_diagnostic(
    facts: SourceIndex, text: str, diagnostic: StackemicDiagnostic
) -> list[CodeAction]:
    code = diagnostic.code
    method = _find_method_for_diagnostic(facts, diagnostic)
    if code == "STACKEMIC_ENDPOINT_SELF_REQUIRED":
        insertion_range = _insert_self_range(method, text, diagnostic)
        return [
            CodeAction(
                title="Add `self`",
                kind="quickfix",
                diagnostic_code=code,
                edit=TextEdit(
                    start_line=insertion_range.start_line,
                    start_col=insertion_range.start_col,
                    end_line=insertion_range.end_line,
                    end_col=insertion_range.end_col,
                    replacement_text="self, " if method is not None and method.args else "self",
                ),
            )
        ]
    if code == "STACKEMIC_ROUTE_PARAM_MISSING":
        return _add_route_parameter(method, text, diagnostic)
    if code == "STACKEMIC_METADATA_MODEL_MISSING":
        return _add_to_stacks(facts, diagnostic)
    if POLICY.get(code) is not None and POLICY[code].category == "graph":
        return [
            CodeAction(
                title="Show the Stackemic output",
                kind="quickfix",
                diagnostic_code=code,
                edit=None,
                command="stackemic.showOutput",
            )
        ]
    if code == "STACKEMIC_ENDPOINT_CLS_FORBIDDEN":
        cls_range = _arg_or_diag_range(method, diagnostic, "cls")
        return [
            CodeAction(
                title="Remove cls parameter",
                kind="quickfix",
                diagnostic_code=code,
                edit=TextEdit(
                    start_line=cls_range.start_line,
                    start_col=cls_range.start_col,
                    end_line=cls_range.end_line,
                    end_col=cls_range.end_col,
                    replacement_text="",
                ),
            )
        ]
    if code == "STACKEMIC_FIELD_TYPE_REQUIRED":
        return [
            CodeAction(
                title="Add missing field type",
                kind="quickfix",
                diagnostic_code=code,
                edit=TextEdit(
                    start_line=diagnostic.range.start_line,
                    start_col=diagnostic.range.end_col,
                    end_line=diagnostic.range.end_line,
                    end_col=diagnostic.range.end_col,
                    replacement_text=": Any",
                ),
            )
        ]
    if code == "STACKEMIC_LEGACY_MODEL_PLUGINS_REMOVED":
        # conservative: remove whole assignment line only when it appears to be class attr only
        line = text.splitlines()[diagnostic.range.start_line - 1]
        if "=" in line:
            return [
                CodeAction(
                    title="Remove legacy model plugin declaration",
                    kind="quickfix",
                    diagnostic_code=code,
                    edit=TextEdit(
                        start_line=diagnostic.range.start_line,
                        start_col=0,
                        end_line=diagnostic.range.start_line,
                        end_col=len(line),
                        replacement_text="",
                    ),
                )
            ]
    if code == "STACKEMIC_DECORATOR_OPTION_UNKNOWN":
        route_fix = _route_option_fix(method, text, diagnostic)
        if route_fix is not None:
            return [route_fix]
        found = _option_at(method, diagnostic)
        option = found[1] if found else None
        option_range = _decorator_option_range(
            diagnostic if option is None else _with_range(diagnostic, option.range), text
        )
        return [
            CodeAction(
                title=f"Remove `{option.name}`" if option else "Remove the unknown option",
                kind="quickfix",
                diagnostic_code=code,
                edit=TextEdit(
                    start_line=option_range.start_line,
                    start_col=option_range.start_col,
                    end_line=option_range.end_line,
                    end_col=option_range.end_col,
                    replacement_text="",
                ),
            )
        ]
    if code == "STACKEMIC_ENDPOINT_SELF_PERSISTENCE_FORBIDDEN":
        return [
            CodeAction(
                title="Replace with Session usage",
                kind="quickfix",
                diagnostic_code=code,
                edit=TextEdit(
                    start_line=diagnostic.range.start_line,
                    start_col=diagnostic.range.start_col,
                    end_line=diagnostic.range.end_line,
                    end_col=diagnostic.range.end_col,
                    replacement_text="Session",
                ),
            )
        ]
    if code in {
        "STACKEMIC_EXTERNAL_PARAM_TYPE_REQUIRED",
        "STACKEMIC_METHOD_EXTERNAL_PARAM_ANY_FORBIDDEN",
    }:
        return []
    return []


def _decorator_option_range(diagnostic: StackemicDiagnostic, text: str) -> SourceRange:
    line_idx = diagnostic.range.start_line - 1
    lines = text.splitlines()
    if line_idx >= len(lines):
        return diagnostic.range
    line = lines[line_idx]
    start_col = diagnostic.range.start_col
    end_col = diagnostic.range.end_col
    if end_col < len(line) and line[end_col] == ",":
        return SourceRange(
            path=diagnostic.range.path,
            start_line=diagnostic.range.start_line,
            start_col=start_col,
            end_line=diagnostic.range.end_line,
            end_col=end_col + 1,
        )
    if start_col > 0 and line[start_col - 1] == ",":
        return SourceRange(
            path=diagnostic.range.path,
            start_line=diagnostic.range.start_line,
            start_col=start_col - 1,
            end_line=diagnostic.range.end_line,
            end_col=end_col,
        )
    return diagnostic.range


def route_actions_for_source(
    facts: SourceIndex, text: str, diagnostics: list[StackemicDiagnostic]
) -> list[CodeAction]:
    return []


_PATH_CONVERTER_TYPES = {"int": "int", "float": "float"}


def _with_range(diagnostic: StackemicDiagnostic, source_range: SourceRange) -> StackemicDiagnostic:
    from dataclasses import replace

    return replace(diagnostic, range=source_range)


def _slice(text: str, source_range: SourceRange) -> str:
    lines = text.splitlines()
    line = lines[source_range.start_line - 1].encode("utf-8")
    return line[source_range.start_col : source_range.end_col].decode("utf-8")


def _add_route_parameter(
    method: SourceMethod | None, text: str, diagnostic: StackemicDiagnostic
) -> list[CodeAction]:
    if method is None or not method.arg_ranges:
        return []
    placeholder = _slice(text, diagnostic.range).strip("{}")
    name, _, converter = placeholder.partition(":")
    annotation = _PATH_CONVERTER_TYPES.get(converter, "str")
    after_self = method.arg_ranges[0]
    return [
        CodeAction(
            title=f"Add parameter `{name}: {annotation}`",
            kind="quickfix",
            diagnostic_code=diagnostic.code,
            edit=TextEdit(
                start_line=after_self.end_line,
                start_col=after_self.end_col,
                end_line=after_self.end_line,
                end_col=after_self.end_col,
                replacement_text=f", {name}: {annotation}",
            ),
        )
    ]


def _option_at(
    method: SourceMethod | None, diagnostic: StackemicDiagnostic
) -> tuple[SourceDecorator, SourceDecoratorOption] | None:
    for decorator in method.decorators if method else ():
        for option in decorator.option_ranges:
            if (option.range.start_line, option.range.start_col) == (
                diagnostic.range.start_line,
                diagnostic.range.start_col,
            ):
                return decorator, option
    return None


def _route_option_fix(
    method: SourceMethod | None, text: str, diagnostic: StackemicDiagnostic
) -> CodeAction | None:
    """`@GET(route="x", summary="y")` becomes `@GET("x", summary="y")`."""
    found = _option_at(method, diagnostic)
    if found is None:
        return None
    decorator, option = found
    if option.name != "route" or not option.source_text or decorator.range is None:
        return None
    if decorator.name_range is None or decorator.range.start_line != decorator.range.end_line:
        return None
    others = [
        f"{item.name}={item.source_text}"
        for item in decorator.option_ranges
        if item is not option and item.source_text
    ]
    call = f"{_slice(text, decorator.name_range)}({', '.join([option.source_text, *others])})"
    return CodeAction(
        title=f"Change to `@{call}`",
        kind="quickfix",
        diagnostic_code=diagnostic.code,
        edit=TextEdit(
            start_line=decorator.range.start_line,
            start_col=decorator.range.start_col,
            end_line=decorator.range.end_line,
            end_col=decorator.range.end_col,
            replacement_text=call,
        ),
    )


def _add_to_stacks(facts: SourceIndex, diagnostic: StackemicDiagnostic) -> list[CodeAction]:
    if not diagnostic.related:
        return []
    model = next((item for item in facts.models if item.name_range == diagnostic.range), None)
    if model is None:
        return []
    related = diagnostic.related[0]
    insert = model.name if related.message.startswith("stacks=[]") else f", {model.name}"
    return [
        CodeAction(
            title=f"Add `{model.name}` to `stacks`",
            kind="quickfix",
            diagnostic_code=diagnostic.code,
            edit=TextEdit(
                start_line=related.range.start_line,
                start_col=related.range.start_col,
                end_line=related.range.end_line,
                end_col=related.range.end_col,
                replacement_text=insert,
                path=related.path,
            ),
        )
    ]


def _find_method_for_diagnostic(
    facts: SourceIndex, diagnostic: StackemicDiagnostic
) -> SourceMethod | None:
    for model in facts.models:
        for method in model.methods:
            if method.range.path != diagnostic.range.path:
                continue
            if _range_contains(method.range, diagnostic.range):
                return method
            for decorator in method.decorators:
                if decorator.range is not None and _range_contains(
                    decorator.range, diagnostic.range
                ):
                    return method
            for arg_range in method.arg_ranges:
                if _range_contains(arg_range, diagnostic.range):
                    return method
            for annotation_range in method.annotation_ranges:
                if annotation_range is not None and _range_contains(
                    annotation_range, diagnostic.range
                ):
                    return method
    return None


def _range_contains(container: SourceRange, inner: SourceRange) -> bool:
    if container.path != inner.path:
        return False
    if inner.start_line < container.start_line or inner.end_line > container.end_line:
        return False
    if inner.start_line == container.start_line and inner.start_col < container.start_col:
        return False
    if inner.end_line == container.end_line and inner.end_col > container.end_col:
        return False
    return True


def _arg_or_diag_range(
    method: SourceMethod | None, diagnostic: StackemicDiagnostic, arg_name: str
) -> SourceRange:
    if method:
        for index, name in enumerate(method.args):
            if name == arg_name:
                if index < len(method.arg_ranges):
                    return method.arg_ranges[index]
    return diagnostic.range


def _insert_self_range(
    method: SourceMethod | None, text: str, diagnostic: StackemicDiagnostic
) -> SourceRange:
    if method:
        if method.arg_ranges:
            first = method.arg_ranges[0]
            return SourceRange(
                path=first.path,
                start_line=first.start_line,
                start_col=first.start_col,
                end_line=first.start_line,
                end_col=first.start_col,
            )
        line_index = max(method.range.start_line - 1, 0)
        lines = text.splitlines()
        if line_index < len(lines):
            line = lines[line_index]
            paren_index = line.find("(")
            if paren_index >= 0:
                return SourceRange(
                    path=method.range.path,
                    start_line=method.range.start_line,
                    start_col=paren_index + 1,
                    end_line=method.range.start_line,
                    end_col=paren_index + 1,
                )
    return diagnostic.range
