"""Docstring and endpoint documentation normalization helpers."""

from __future__ import annotations

import inspect
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, cast


@dataclass
class ExternalDocs:
    """External documentation reference for OpenAPI."""

    url: str
    description: str = ""

    def to_dict(self) -> Dict[str, Any]:
        result = {"url": self.url}
        if self.description:
            result["description"] = self.description
        return result


@dataclass
class EndpointDoc:
    """Structured endpoint documentation for OpenAPI."""

    summary: str = ""
    description: str = ""
    tags: List[str] = field(default_factory=list)
    request_body_description: str = ""
    response_description: str = ""
    examples: List[str] = field(default_factory=list)
    deprecated: bool = False
    operation_id: Optional[str] = None
    external_docs: Optional[ExternalDocs] = None
    returns: str = ""
    extra: Dict[str, Any] = field(default_factory=dict)
    parameters: Dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        result = {
            "summary": self.summary,
            "description": self.description,
            "tags": self.tags,
            "request_body_description": self.request_body_description,
            "response_description": self.response_description,
            "examples": self.examples,
            "deprecated": self.deprecated,
            "operation_id": self.operation_id,
            "returns": self.returns,
            "extra": self.extra,
            "parameters": self.parameters,
        }
        if self.external_docs:
            result["external_docs"] = self.external_docs.to_dict()
        return result


def _build_doc(
    doc_obj: Any,
    summary: Optional[str],
    description: Optional[str],
    tags: Optional[List[str]],
    examples: Optional[List[str]],
    returns: Optional[str],
    *,
    request_body_description: Optional[str] = None,
    response_description: Optional[str] = None,
    deprecated: Optional[bool] = None,
    operation_id: Optional[str] = None,
    external_docs: Optional[Any] = None,
) -> Optional[Dict[str, Any]]:
    """Build documentation dict from supported decorator inputs."""
    try:
        if doc_obj is not None and hasattr(doc_obj, "to_dict"):
            return cast(Dict[str, Any], doc_obj.to_dict())
        if isinstance(doc_obj, dict):
            return doc_obj

        all_fields = (
            summary,
            description,
            tags,
            examples,
            returns,
            request_body_description,
            response_description,
            deprecated,
            operation_id,
            external_docs,
        )
        if any(v is not None for v in all_fields):
            result: Dict[str, Any] = {
                "summary": summary or "",
                "description": description or "",
                "tags": tags or [],
                "request_body_description": request_body_description or "",
                "response_description": response_description or "",
                "examples": examples or [],
                "deprecated": deprecated or False,
                "operation_id": operation_id,
                "returns": returns or "",
                "extra": {},
            }
            if external_docs is not None:
                if hasattr(external_docs, "to_dict"):
                    result["external_docs"] = external_docs.to_dict()
                elif isinstance(external_docs, dict):
                    result["external_docs"] = external_docs
            return result
    except Exception:
        pass
    return None


def normalize_docstring(text: Optional[Any]) -> str:
    """Normalize docstrings or arbitrary text using inspect-compatible cleanup."""
    return inspect.cleandoc(str(text).strip()) if text else ""


def _split_docstring_parts(text: str) -> Dict[str, str]:
    """Split normalized text into summary and description chunks."""
    if not text:
        return {"summary": "", "description": ""}

    parts = text.split("\n\n", 1)
    summary = parts[0].strip()
    description = parts[1].strip() if len(parts) > 1 else ""
    return {"summary": summary, "description": description}


_ARGS_SECTION_HEADER = "Args:"

_ARGS_ENTRY_PATTERN = re.compile(
    r"^(?P<name>[A-Za-z_][A-Za-z0-9_]*)"
    r"(?:\s*\((?P<type>[^)]*)\))?"
    r"\s*:\s?(?P<text>.*)$"
)

_FENCE_PATTERN = re.compile(r"^(?:`{3,}|~{3,})")

_UNPUBLISHABLE_DOC_NAMES = ("self", "cls")


def _endpoint_doc_location(handler: Any) -> str:
    """Return the endpoint location used in parameter-documentation errors."""
    return (
        getattr(handler, "__qualname__", None) or getattr(handler, "__name__", None) or "<endpoint>"
    )


def _validate_documented_parameter_name(
    name: str,
    signature_parameters: Dict[str, inspect.Parameter],
    location: str,
) -> None:
    """Fail unless ``name`` is a publishable handler argument."""
    parameter = signature_parameters.get(name)
    if parameter is None:
        documented = ", ".join(signature_parameters) or "none"
        raise ValueError(
            f"{location}: Args: documents '{name}', which is not a handler "
            f"argument. Handler arguments: {documented}."
        )
    if name in _UNPUBLISHABLE_DOC_NAMES or parameter.kind in (
        inspect.Parameter.VAR_POSITIONAL,
        inspect.Parameter.VAR_KEYWORD,
    ):
        raise ValueError(
            f"{location}: Args: documents '{name}', which is not a publishable endpoint argument."
        )


def _join_args_paragraphs(paragraphs: List[List[str]]) -> str:
    """Render accumulated entry paragraphs as flowing prose."""
    rendered = [" ".join(part for part in paragraph if part) for paragraph in paragraphs]
    return "\n\n".join(text for text in rendered if text)


def _parse_args_block(
    lines: List[str],
    start: int,
    location: str,
    signature_parameters: Dict[str, inspect.Parameter],
) -> tuple[List[tuple[str, str]], int]:
    """Parse one indented ``Args:`` block into entries.

    Return the ``(name, prose)`` entries in author order and the index of the
    first line after the block. The block ends at the first non-blank
    top-level line or the end of text.
    """
    entries: List[tuple[str, str]] = []
    names: set[str] = set()
    current_name: Optional[str] = None
    current_paragraphs: List[List[str]] = []
    current_indent = 0
    pending_blank = False
    index = start
    while index < len(lines):
        line = lines[index]
        stripped = line.strip()
        if not stripped:
            pending_blank = True
            index += 1
            continue
        indent = len(line) - len(line.lstrip())
        if indent == 0:
            break
        match = _ARGS_ENTRY_PATTERN.match(stripped)
        if current_name is None or (match is not None and indent <= current_indent):
            if match is None:
                raise ValueError(
                    f"{location}: Args: entry {stripped!r} is malformed; expected "
                    "'name: text' or 'name (type): text'."
                )
            name = match.group("name")
            if name in names:
                raise ValueError(f"{location}: Args: documents '{name}' more than once.")
            _validate_documented_parameter_name(name, signature_parameters, location)
            if current_name is not None:
                entries.append((current_name, _join_args_paragraphs(current_paragraphs)))
            current_name = name
            names.add(name)
            current_paragraphs = [[match.group("text").strip()]]
            current_indent = indent
            pending_blank = False
        elif current_name is not None and indent > current_indent:
            if pending_blank and current_paragraphs[-1]:
                current_paragraphs.append([])
            pending_blank = False
            current_paragraphs[-1].append(stripped)
        else:
            raise ValueError(
                f"{location}: Args: entry {stripped!r} is malformed; expected "
                "'name: text' or 'name (type): text'."
            )
        index += 1
    if current_name is not None:
        entries.append((current_name, _join_args_paragraphs(current_paragraphs)))
    for name, prose in entries:
        if not prose:
            raise ValueError(f"{location}: Args: documents '{name}' without description text.")
    return entries, index


def parse_endpoint_parameter_docs(text: str, handler: Any) -> tuple[Dict[str, str], str]:
    """Parse the bounded top-level ``Args:`` section from a cleaned docstring.

    Return ``(parameters, remaining_text)``: ``parameters`` maps handler
    argument names to documented prose and ``remaining_text`` is the docstring
    with only the parsed ``Args:`` blocks removed. Entries support
    ``name: text`` and ``name (type text): text`` with indented continuation
    lines and paragraphs; parenthesized type text is documentation only.
    Apparent headings inside fenced code stay narrative text. Duplicate
    entries, malformed entries, unknown handler names, and non-publishable
    targets fail with the endpoint and argument location.
    """
    parameters: Dict[str, str] = {}
    location = _endpoint_doc_location(handler)
    signature_parameters = dict(inspect.signature(handler).parameters)
    lines = text.split("\n")
    kept: List[str] = []
    in_fence = False
    skip_blanks = False
    index = 0
    while index < len(lines):
        line = lines[index]
        stripped = line.strip()
        top_level = not line[:1].isspace()
        if top_level and _FENCE_PATTERN.match(stripped):
            in_fence = not in_fence
            kept.append(line)
            skip_blanks = False
            index += 1
            continue
        if not in_fence and top_level and stripped == _ARGS_SECTION_HEADER:
            entries, block_end = _parse_args_block(lines, index + 1, location, signature_parameters)
            if not entries:
                # An ``Args:`` header without an indented block is unsupported
                # section style: keep it as narrative text.
                kept.append(line)
                skip_blanks = False
                index += 1
                continue
            for name, prose in entries:
                if name in parameters:
                    raise ValueError(f"{location}: Args: documents '{name}' more than once.")
                parameters[name] = prose
            while kept and not kept[-1].strip():
                kept.pop()
            if kept:
                kept.append("")
            skip_blanks = True
            index = block_end
            continue
        if skip_blanks and not stripped:
            index += 1
            continue
        skip_blanks = False
        kept.append(line)
        index += 1
    if skip_blanks and kept and not kept[-1].strip():
        kept.pop()
    return parameters, "\n".join(kept)


def _merge_explicit_parameters(
    explicit: Any,
    parsed: Dict[str, str],
    method_obj: Any,
) -> Dict[str, str]:
    """Merge explicit ``doc.parameters`` entries over parsed ``Args:`` entries."""
    if explicit is None:
        explicit = {}
    if not isinstance(explicit, Mapping):
        raise TypeError("endpoint doc parameters must be a mapping of argument names to text")
    location = _endpoint_doc_location(method_obj)
    signature_parameters = dict(inspect.signature(method_obj).parameters)
    merged: Dict[str, str] = dict(parsed)
    for name, prose in explicit.items():
        if not isinstance(name, str) or not isinstance(prose, str):
            raise TypeError(
                f"{location}: endpoint doc parameters must map argument names to strings."
            )
        _validate_documented_parameter_name(name, signature_parameters, location)
        merged[name] = prose
    return merged


def doc_payload_from_docstring(obj: Any) -> Dict[str, str]:
    """Return a normalized `{summary, description}` doc payload."""
    text = inspect.getdoc(obj)
    if not text:
        return {"summary": "", "description": ""}
    return _split_docstring_parts(normalize_docstring(text))


def _doc_payload_from_mapping(payload: Mapping[str, Any]) -> Dict[str, str]:
    """Return normalized class docs from an explicit mapping payload."""
    return {
        "summary": normalize_docstring(payload.get("summary")),
        "description": normalize_docstring(payload.get("description")),
    }


def _explicit_class_docs_payload(cls: Any) -> Dict[str, str] | None:
    """Return class-level docs from `__docs__` when the class declares it."""
    if "__docs__" not in getattr(cls, "__dict__", {}):
        return None

    docs = getattr(cls, "__docs__")
    if isinstance(docs, str):
        return _split_docstring_parts(normalize_docstring(docs))
    if isinstance(docs, Mapping):
        return _doc_payload_from_mapping(docs)

    raise TypeError("__docs__ must be a string or mapping with summary/description fields")


def _coalesce_docstring_part(existing: Any, fallback: str) -> str:
    """Return fallback when existing doc value is effectively empty."""
    if isinstance(existing, str) and existing.strip():
        return existing
    return fallback


def merge_endpoint_doc(metadata_doc: Optional[Any], method_obj: Any) -> Dict[str, Any]:
    """Merge decorator doc payload with method docstring fallback."""
    payload = (
        _build_doc(
            doc_obj=metadata_doc,
            summary=None,
            description=None,
            tags=None,
            examples=None,
            returns=None,
        )
        or {}
    )

    if not isinstance(payload, dict):
        payload = {}

    if not isinstance(payload.get("extra"), dict):
        payload["extra"] = {}

    docstring_text = inspect.getdoc(method_obj)
    parsed_parameters: Dict[str, str] = {}
    if docstring_text:
        cleaned_text = normalize_docstring(docstring_text)
        parsed_parameters, cleaned_text = parse_endpoint_parameter_docs(cleaned_text, method_obj)
        docstring_payload = _split_docstring_parts(cleaned_text)
    else:
        docstring_payload = {"summary": "", "description": ""}

    payload.setdefault("summary", "")
    payload.setdefault("description", "")
    payload["summary"] = _coalesce_docstring_part(
        payload.get("summary"), docstring_payload["summary"]
    )
    payload["description"] = _coalesce_docstring_part(
        payload.get("description"),
        docstring_payload["description"],
    )
    payload["parameters"] = _merge_explicit_parameters(
        payload.get("parameters"), parsed_parameters, method_obj
    )

    return payload


def class_doc_payload(cls: Any) -> Dict[str, str]:
    """Return normalized `{summary, description}` payload for class documentation."""
    explicit_payload = _explicit_class_docs_payload(cls)
    if explicit_payload is not None:
        return explicit_payload
    return _split_docstring_parts(normalize_docstring(cls.__dict__.get("__doc__")))


__all__ = [
    "EndpointDoc",
    "ExternalDocs",
    "class_doc_payload",
    "doc_payload_from_docstring",
    "merge_endpoint_doc",
    "normalize_docstring",
    "parse_endpoint_parameter_docs",
]
