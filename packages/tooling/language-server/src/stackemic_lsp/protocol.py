from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, fields, is_dataclass
from pathlib import Path
from typing import Any, Protocol, cast
from urllib.parse import urlparse

from lsprotocol.types import Diagnostic
from stackemic.paths.file_url import path_from_file_url
from stackemic.tooling.analysis.diagnostic_policy import POLICY, docs_url
from stackemic.tooling.analysis.reconciled_types import ProjectAnalysis, ReconciledDocument
from stackemic.tooling.analysis.types import (
    CodeAction,
    CompletionItem,
    SemanticToken,
    SourceRange,
    StackemicDiagnostic,
)


@dataclass(frozen=True)
class CommandRequest:
    command: str
    uri: str
    text: str
    path: str
    line: int | None = None
    character: int | None = None


class _TextDocument(Protocol):
    uri: str
    text: str
    version: int


def _path_for_uri(uri: str) -> Path:
    parsed = urlparse(uri)
    if parsed.scheme == "file":
        return path_from_file_url(uri)
    return Path(uri)


def _text_document(params: object) -> _TextDocument:
    return cast(_TextDocument, getattr(params, "text_document"))


def _content_changes(params: object) -> list[object]:
    changes = getattr(params, "content_changes", None)
    return list(cast(Iterable[object], changes)) if changes is not None else []


def _position(params: object) -> object:
    return getattr(params, "position")


def _line_character(position: object) -> tuple[int, int]:
    return int(getattr(position, "line", 0)), int(getattr(position, "character", 0))


def _source_line(source: str, line: int) -> str:
    lines = source.splitlines(keepends=True)
    if line < 0 or line >= len(lines):
        return ""
    return lines[line].removesuffix("\n").removesuffix("\r")


def _utf8_byte_column_to_utf16(line: str, byte_column: int) -> int:
    prefix = line.encode("utf-8")[: max(byte_column, 0)].decode("utf-8", errors="ignore")
    return len(prefix.encode("utf-16-le")) // 2


def source_position_to_lsp(line: int, byte_column: int, source: str) -> dict[str, int]:
    return {
        "line": max(line, 0),
        "character": (
            _utf8_byte_column_to_utf16(_source_line(source, line), byte_column)
            if source
            else max(byte_column, 0)
        ),
    }


def source_range_to_lsp(range_: SourceRange, source: str = "") -> dict[str, Any]:
    return {
        "start": source_position_to_lsp(range_.start_line - 1, range_.start_col, source),
        "end": source_position_to_lsp(range_.end_line - 1, range_.end_col, source),
    }


def diagnostic_to_lsp(diag: StackemicDiagnostic, source: str = "") -> dict[str, Any]:
    severity_map = {
        "error": 1,
        "warning": 2,
        "info": 3,
    }
    payload: dict[str, Any] = {
        "code": diag.code,
        "message": diag.message,
        "severity": severity_map.get(diag.severity, 1),
        "range": source_range_to_lsp(diag.range, source),
        "source": diag.source,
    }
    policy = POLICY.get(diag.code)
    if policy is not None:
        payload["codeDescription"] = {"href": docs_url(diag.code)}
        if policy.deprecated:
            payload["tags"] = [2]
    if diag.related:
        payload["relatedInformation"] = [
            {
                "location": {
                    "uri": related.path.as_uri(),
                    "range": source_range_to_lsp(related.range, ""),
                },
                "message": related.message,
            }
            for related in diag.related
        ]
    return payload


def completion_to_lsp(item: CompletionItem) -> dict[str, Any]:
    kind_map = {
        "decorator": 3,
        "decorator_option": 5,
        "magic_variable": 6,
        "field_parameter": 5,
        "session_symbol": 6,
        "plugin_option": 5,
        "endpoint_option": 5,
        "stack_name": 9,
        "client_operation": 9,
        "model_name": 7,
        "route_placeholder": 7,
        "policy_key": 6,
        "enum_value": 12,
    }

    return {
        "label": item.label,
        "kind": kind_map.get(item.kind, 14),
        "detail": item.detail,
        "insertText": item.insert_text,
        "sortText": item.sort_text or item.label,
        "documentation": {"kind": "markdown", "value": item.kind},
    }


def _extract_diag_payload(
    uri: str, result: ProjectAnalysis | object, source: str = ""
) -> list[dict[str, Any]]:
    all_diagnostics = list(getattr(result, "diagnostics", tuple()))
    return [diagnostic_to_lsp(d, source) for d in all_diagnostics]


def _diagnostic_payload_to_protocol(payload: dict[str, Any]) -> Diagnostic:
    from lsprotocol.types import (
        CodeDescription,
        DiagnosticRelatedInformation,
        DiagnosticSeverity,
        DiagnosticTag,
        Location,
        Position,
        Range,
    )
    from lsprotocol.types import Diagnostic as LsDiagnostic

    def _range(payload_range: dict[str, Any]) -> Range:
        return Range(
            start=Position(
                line=int(payload_range["start"]["line"]),
                character=int(payload_range["start"]["character"]),
            ),
            end=Position(
                line=int(payload_range["end"]["line"]),
                character=int(payload_range["end"]["character"]),
            ),
        )

    range_payload = payload.get("range", {})
    start = range_payload.get("start", {}) if isinstance(range_payload, dict) else {}
    end = range_payload.get("end", {}) if isinstance(range_payload, dict) else {}
    severity = payload.get("severity")
    return LsDiagnostic(
        range=Range(
            start=Position(
                line=int(start.get("line", 0)),
                character=int(start.get("character", 0)),
            ),
            end=Position(
                line=int(end.get("line", 0)),
                character=int(end.get("character", 0)),
            ),
        ),
        message=str(payload.get("message", "")),
        severity=DiagnosticSeverity(int(severity)) if severity is not None else None,
        code=payload.get("code") if isinstance(payload.get("code"), (int, str)) else None,
        source=str(payload.get("source")) if payload.get("source") is not None else None,
        code_description=(
            CodeDescription(href=payload["codeDescription"]["href"])
            if payload.get("codeDescription")
            else None
        ),
        tags=[DiagnosticTag(tag) for tag in payload["tags"]] if payload.get("tags") else None,
        related_information=(
            [
                DiagnosticRelatedInformation(
                    location=Location(
                        uri=item["location"]["uri"], range=_range(item["location"]["range"])
                    ),
                    message=item["message"],
                )
                for item in payload["relatedInformation"]
            ]
            if payload.get("relatedInformation")
            else None
        ),
    )


def endpoint_hover_result(
    model_name: str,
    method_name: str,
    analysis: ReconciledDocument | ProjectAnalysis,
) -> dict[str, Any]:
    document = analysis.document if isinstance(analysis, ProjectAnalysis) else analysis

    model = next((m for m in document.models if m.metadata_name == model_name), None)
    if model is None:
        return {"contents": {"kind": "markdown", "value": f"Model `{model_name}` not indexed."}}

    if model.source is None:
        return {"contents": {"kind": "markdown", "value": f"Model `{model_name}` not indexed."}}

    method = next((m for m in model.source.methods if m.name == method_name), None)
    if method is None:
        return {"contents": {"kind": "markdown", "value": f"Endpoint `{method_name}` not found."}}

    endpoint = next(
        (
            e
            for e in document.endpoints
            if e.source == method and e.model_name == model.metadata_name
        ),
        None,
    )
    if endpoint is None:
        return {
            "contents": {
                "kind": "markdown",
                "value": f"Endpoint `{model_name}.{method_name}` metadata is missing.",
            }
        }
    from stackemic.tooling.analysis.hovers import endpoint_hover

    return cast(dict[str, Any], endpoint_hover(method, model.source, endpoint, document))


def code_action_to_lsp(
    action: CodeAction,
    uri: str,
    source: str = "",
    diagnostic: StackemicDiagnostic | None = None,
) -> dict[str, Any]:
    """A quick fix: an edit of this or another file, or an editor command."""
    edit = action.edit
    edit_range = (
        {
            "start": source_position_to_lsp(edit.start_line - 1, edit.start_col, source),
            "end": source_position_to_lsp(edit.end_line - 1, edit.end_col, source),
        }
        if edit is not None and edit.path is None
        else {
            "start": {"line": edit.start_line - 1, "character": edit.start_col},
            "end": {"line": edit.end_line - 1, "character": edit.end_col},
        }
        if edit is not None
        else None
    )
    diagnostic_payload = (
        diagnostic_to_lsp(diagnostic, source)
        if diagnostic is not None
        else {
            "code": action.diagnostic_code,
            "message": action.diagnostic_code,
            "range": edit_range,
        }
    )
    payload: dict[str, Any] = {
        "title": action.title,
        "kind": action.kind,
        "diagnostics": [diagnostic_payload],
        "isPreferred": True,
    }
    if edit is not None:
        target = edit.path.as_uri() if edit.path is not None else uri
        payload["edit"] = {
            "changes": {target: [{"range": edit_range, "newText": edit.replacement_text}]}
        }
    if action.command is not None:
        payload["command"] = {"title": action.title, "command": action.command}
    return payload


SEMANTIC_TOKEN_TYPES = (
    "class",
    "property",
    "function",
    "parameter",
    "variable",
    "string",
)

SEMANTIC_TOKEN_MODIFIERS = (
    "stackemic",
    "metadata",
    "missingMetadata",
    "inactiveRoute",
    "plugin",
    "policy",
    "fieldParam",
    "externalParam",
    "unsupportedOperation",
    "blockedMode",
    "explicitOverride",
    "methodState",
)


def semantic_tokens_to_lsp(
    tokens: tuple[SemanticToken, ...], source: str = ""
) -> dict[str, list[int]]:
    data: list[int] = []
    prev_line = 0
    prev_col = 0
    sorted_tokens = sorted(
        tokens,
        key=lambda t: (t.range.start_line - 1, t.range.start_col),
    )

    for token in sorted_tokens:
        token_type = (
            SEMANTIC_TOKEN_TYPES.index(token.token_type)
            if token.token_type in SEMANTIC_TOKEN_TYPES
            else 0
        )
        modifier_bits = 0
        for modifier in token.modifiers:
            if modifier in SEMANTIC_TOKEN_MODIFIERS:
                modifier_bits |= 1 << SEMANTIC_TOKEN_MODIFIERS.index(modifier)

        line_delta = token.range.start_line - 1 - prev_line
        start_col = source_position_to_lsp(
            token.range.start_line - 1, token.range.start_col, source
        )["character"]
        end_col = source_position_to_lsp(token.range.end_line - 1, token.range.end_col, source)[
            "character"
        ]
        col_delta = start_col - prev_col if line_delta == 0 else start_col
        prev_line = token.range.start_line - 1
        prev_col = start_col
        length = max(end_col - start_col, 0)

        data.extend((line_delta, col_delta, length, token_type, modifier_bits))

    return {"data": data}


def jsonable_metadata(value: object) -> object:
    """Return stable JSON-compatible data for command responses."""
    if is_dataclass(value) and not isinstance(value, type):
        return {
            field.name: jsonable_metadata(getattr(value, field.name)) for field in fields(value)
        }
    if isinstance(value, dict):
        return {str(key): jsonable_metadata(item) for key, item in value.items()}
    if isinstance(value, (tuple, list, set, frozenset)):
        return [jsonable_metadata(item) for item in value]
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, type):
        return f"{value.__module__}.{value.__qualname__}"
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return str(value)


def parse_command_request(command: str, arguments: Sequence[Any]) -> CommandRequest:
    payload = arguments[0] if arguments else {}
    if not isinstance(payload, dict):
        raise ValueError(f"{command} expects a structured object argument")
    uri = str(payload.get("uri") or "")
    if not uri:
        raise ValueError(f"{command} requires a uri")
    text = str(payload.get("text") or "")
    path = str(payload.get("path") or uri)
    line = payload.get("line")
    character = payload.get("character")
    return CommandRequest(
        command=command,
        uri=uri,
        text=text,
        path=path,
        line=int(line) if line is not None else None,
        character=int(character) if character is not None else None,
    )
