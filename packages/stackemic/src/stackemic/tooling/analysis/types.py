"""Typed DTOs shared by all analyzer modules."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from .source_types import (
    SourceBodyReference,
    SourceDecorator,
    SourceExpression,
    SourceField,
    SourceIndex,
    SourceMagic,
    SourceMethod,
    SourceModel,
    SourcePlugin,
    SourcePluginOption,
    SourceRange,
    SourceStackCall,
)


@dataclass(frozen=True)
class RelatedLocation:
    """Another place in the project that explains a diagnostic."""

    path: Path
    range: SourceRange
    message: str


@dataclass(frozen=True)
class StackemicDiagnostic:
    code: str
    message: str
    severity: Literal["error", "warning", "info"]
    range: SourceRange
    source: str = "stackemic"
    quick_fix: str | None = None
    related: tuple[RelatedLocation, ...] = ()


@dataclass(frozen=True)
class ImportAlias:
    name: str
    alias: str


@dataclass(frozen=True)
class CompletionItem:
    label: str
    kind: str
    detail: str
    insert_text: str
    sort_text: str = ""


@dataclass(frozen=True)
class TextEdit:
    start_line: int
    start_col: int
    end_line: int
    end_col: int
    replacement_text: str
    # The file to edit when it is not the file of the diagnostic.
    path: Path | None = None


@dataclass(frozen=True)
class CodeAction:
    title: str
    kind: str
    diagnostic_code: str
    edit: TextEdit | None
    # An editor command to run instead of, or after, the edit.
    command: str | None = None


@dataclass(frozen=True)
class AnalysisResult:
    facts: SourceIndex
    diagnostics: tuple[StackemicDiagnostic, ...]
    runtime_diagnostics: tuple[StackemicDiagnostic, ...] = ()


@dataclass(frozen=True)
class SemanticToken:
    range: SourceRange
    token_type: str
    modifiers: tuple[str, ...] = ()


def magic_map(model: SourceModel) -> dict[str, SourceMagic]:
    return {entry.name: entry for entry in model.magic}


def empty_document_facts(path: Path) -> SourceIndex:
    return SourceIndex(
        path=path,
        models=tuple(),
        stack_calls=tuple(),
        plugins=tuple(),
        plugin_calls=tuple(),
        plugin_classes=tuple(),
    )


__all__ = [
    "CompletionItem",
    "CodeAction",
    "StackemicDiagnostic",
    "ImportAlias",
    "AnalysisResult",
    "SemanticToken",
    "TextEdit",
    "SourceIndex",
    "SourceModel",
    "SourceMethod",
    "SourceField",
    "SourceDecorator",
    "SourceBodyReference",
    "SourceMagic",
    "SourceStackCall",
    "SourceExpression",
    "SourcePlugin",
    "SourcePluginOption",
    "magic_map",
    "empty_document_facts",
    "SourceRange",
]
