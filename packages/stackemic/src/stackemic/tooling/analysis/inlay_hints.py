"""Inlay hints that show the app graph on the framework objects.

Placement rules:

- A summary hint sits at the end of the line it summarizes: Stacks, models, fields,
  routes after their HTTP decorator, Session calls, calls to other Stacks, the app.
- A type or role hint sits right after the parameter it describes.
- One summary hint per line; a fact that cannot be established shows nothing.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

from .app_graph import BODY_METHODS, AppGraph, http_method, plural, short_type
from .metadata_types import MetadataRoute
from .method_contracts import MethodContract
from .reconciled_types import ReconciledDocument, ReconciledField, ReconciledModel
from .source_types import SourceField, SourceMethod, SourceRange

_LINE_BREAK = re.compile(r"\r\n|\r|\n")
_SESSION_VERBS = {
    "add": "insert",
    "merge": "upsert",
    "delete": "delete",
    "query": "select",
    "get": "select",
}
_UNINFORMATIVE_RETURNS = frozenset({"BaseModel", "list[BaseModel]"})


@dataclass(frozen=True)
class InlayHint:
    line: int
    character: int
    label: str
    kind: Literal["type", "parameter", "status"] = "type"
    padding_left: bool = False
    padding_right: bool = False


class _HintBuilder:
    def __init__(self, document: ReconciledDocument, source: str) -> None:
        self.document = document
        self.graph = AppGraph(document)
        self.lines = _LINE_BREAK.split(source)
        self.hints: list[InlayHint] = []
        self.summarized_lines: set[int] = set()

    def end_of_line(self, line: int, label: str) -> None:
        """Add a summary at the end of the 1-based `line`; the first one per line wins."""
        index = line - 1
        if not 0 <= index < len(self.lines) or index in self.summarized_lines or not label:
            return
        self.summarized_lines.add(index)
        self.hints.append(
            InlayHint(
                line=index,
                character=len(self.lines[index].encode("utf-8")),
                label=label,
                kind="status",
                padding_left=True,
            )
        )

    def build(self) -> tuple[InlayHint, ...]:
        for model in self.document.models:
            if model.source is not None:
                self._model(model)
        self._app()
        return tuple(sorted(self.hints, key=lambda hint: (hint.line, hint.character)))

    # Models and Stacks ------------------------------------------------------------

    def _model(self, model: ReconciledModel) -> None:
        source = model.source
        assert source is not None
        facts = self.graph.stack_facts(model)
        is_stack = facts.endpoints > 0 or source.is_stack_surface
        parts: list[str] = []
        if facts.over:
            parts.append(f"over {facts.over}")
        if facts.table:
            parts.append(facts.table)
        if is_stack:
            if facts.base:
                parts.append(facts.base)
            parts.append(plural(facts.endpoints, "endpoint"))
        elif facts.used_by:
            parts.append(f"used by {', '.join(facts.used_by)}")
        tablename = next((item for item in source.magic if item.name == "__tablename__"), None)
        generated = f"+ {', '.join(facts.generated)}" if facts.generated else ""
        if generated and tablename is None:
            parts.append(generated)
        if source.name_range is not None:
            self.end_of_line(source.name_range.start_line, " · ".join(parts))
        if generated and tablename is not None:
            self.end_of_line(tablename.range.end_line, generated)
        for field in model.fields:
            if field.source is not None:
                self._field(field, field.source)
        contracts = {
            contract.source: contract
            for contract in self.document.method_contracts
            if contract.source is not None
        }
        for method in source.methods:
            verb = http_method(method)
            if verb is None:
                continue
            endpoint = next(
                (item for item in self.document.endpoints if item.source == method), None
            )
            route = endpoint.metadata if endpoint is not None else None
            if route is not None:
                decorator = next(item for item in method.decorators if item.name.upper() == verb)
                # A method named after its verb, such as `def get(...)`, has no decorator
                # line: its route goes at the end of the signature.
                route_line: int | None
                if (
                    decorator.range is not None
                    and decorator.range.end_line < method.range.start_line
                ):
                    route_line = decorator.range.end_line
                else:
                    route_line = method.header_end_line
                if route_line is not None:
                    self.end_of_line(route_line, self._route_label(route))
            contract = contracts.get(method)
            if contract is not None:
                self._parameters(contract, verb)
                self._return(method, contract)
            self._body(method)

    def _route_label(self, route: MetadataRoute) -> str:
        policies = route.options.get("policies") if isinstance(route.options, dict) else None
        auth = policies.get("auth") if isinstance(policies, dict) else None
        required = isinstance(auth, dict) and auth.get("required") is True
        return f"{route.path} · auth required" if required else route.path

    def _field(self, field: ReconciledField, source: SourceField) -> None:
        column = source.column
        parts: list[str] = []
        if column is not None and column.primary_key:
            parts.append("PK")
        else:
            required = (
                field.metadata.required
                if field.metadata is not None
                else column is not None and column.nullable is False
            )
            if required:
                parts.append("required")
            if column is not None and column.unique:
                parts.append("unique")
            if column is not None and column.foreign_table:
                parts.append(f"→ {column.foreign_table}")
        self.end_of_line(source.statement_end_line or source.line, " · ".join(parts))

    # Endpoints --------------------------------------------------------------------

    def _parameters(self, contract: MethodContract, verb: str) -> None:
        for parameter in contract.parameters:
            if parameter.role == "self":
                if parameter.annotation_range is None:
                    self._after(parameter.range, ": EndpointContext", kind="type")
                continue
            role = (
                "path" if parameter.role == "route" else "body" if verb in BODY_METHODS else "query"
            )
            if parameter.annotation_range is None:
                label = (
                    f": {parameter.resolved_type} [{role}]"
                    if parameter.resolved_type
                    else f" [{role}]"
                )
                self._after(parameter.range, label, kind="type")
            else:
                self._after(parameter.annotation_range, f"[{role}]", kind="parameter", left=True)

    def _after(
        self,
        source_range: SourceRange,
        label: str,
        *,
        kind: Literal["type", "parameter", "status"],
        left: bool = False,
    ) -> None:
        self.hints.append(
            InlayHint(
                line=source_range.end_line - 1,
                character=source_range.end_col,
                label=label,
                kind=kind,
                padding_left=left,
            )
        )

    def _return(self, method: SourceMethod, contract: MethodContract) -> None:
        route = contract.metadata
        if route is None or method.header_end_line is None:
            return
        resolved = short_type(route.type_info.get("return_type"))
        authored = short_type(method.returns)
        if resolved and resolved not in _UNINFORMATIVE_RETURNS and resolved != authored:
            self.end_of_line(method.header_end_line, f"→ {resolved}")

    def _body(self, method: SourceMethod) -> None:
        constructors = dict(method.local_constructors)
        for reference in method.body_references:
            if reference.kind != "attribute_call" or reference.call_range is None:
                continue
            owner, _, member = reference.name.partition(".")
            if not member or "." in member:
                continue
            argument = reference.arguments[0] if reference.arguments else None
            if owner == "Session":
                verb = _SESSION_VERBS.get(member)
                target = argument if verb == "select" else constructors.get(argument or "")
                table = self.graph.table_for_class(target) if target and verb else None
                if table:
                    self.end_of_line(reference.call_range.end_line, f"{verb} {table}")
                continue
            if owner in {"self", "cls"}:
                continue
            route = self.graph.route_for_call(owner, member)
            if route is not None:
                self.end_of_line(
                    reference.call_range.end_line,
                    f"→ {owner} · {route.http_method.upper()} {route.path}",
                )

    # The app -----------------------------------------------------------------------

    def _app(self) -> None:
        metadata = self.document.metadata
        if metadata is None:
            return
        for app in self.document.source.app_calls:
            if metadata.application_id:
                self.end_of_line(
                    app.range.start_line,
                    " · ".join(
                        (
                            metadata.application_id,
                            plural(len(metadata.stacks), "stack"),
                            plural(len(metadata.routes), "route"),
                        )
                    ),
                )
            if app.stacks_range is not None:
                bases = [self.graph.stack_base(name) for name in app.stacks]
                if all(bases):
                    self.end_of_line(
                        app.stacks_range.end_line, ", ".join(base for base in bases if base)
                    )


def inlay_hints_for_result(document: ReconciledDocument, source: str) -> tuple[InlayHint, ...]:
    """Return the app graph hints for one document and its current text."""
    return _HintBuilder(document, source).build()


__all__ = ["InlayHint", "inlay_hints_for_result"]
