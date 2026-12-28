"""Terminal startup causes recorded by the persistent application runtime.

A runtime that fails before it serves records the root exception of its failure:
the startup error file, the coordination failure record, and the launcher
message all carry the same bounded description.
"""

from __future__ import annotations

import traceback
from typing import Any

_MAX_CHAIN_LINKS = 8
_MAX_MESSAGE_CHARACTERS = 1000
_MAX_TRACEBACK_CHARACTERS = 8000
_TRUNCATED = " [truncated]"
_TRACEBACK_TRUNCATED = "[traceback truncated]\n"
_CAUSE_FIELDS = frozenset({"type", "message", "chain", "traceback"})
_LINK_FIELDS = frozenset({"type", "message"})


def describe_startup_cause(exc: BaseException) -> dict[str, Any]:
    """Describe the exception chain of ``exc``, ending at its root exception.

    The chain follows ``__cause__`` and then ``__context__`` when the context is
    not suppressed. ``type`` and ``message`` name the root exception; ``chain``
    lists the exceptions from ``exc`` to the root, and a long chain keeps its
    outermost links and its root; ``traceback`` holds the end of the formatted
    traceback of the whole chain.
    """

    chain: list[BaseException] = []
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        chain.append(current)
        current = current.__cause__ or (
            None if current.__suppress_context__ else current.__context__
        )
    if len(chain) > _MAX_CHAIN_LINKS:
        # Keep the outermost exceptions and the root, which names the real failure.
        chain = [*chain[: _MAX_CHAIN_LINKS - 1], chain[-1]]
    links = [
        {"type": type(link).__name__, "message": _bounded(str(link), _MAX_MESSAGE_CHARACTERS)}
        for link in chain
    ]
    return {
        "type": links[-1]["type"],
        "message": links[-1]["message"],
        "chain": links,
        "traceback": _bounded_traceback(exc),
    }


def read_startup_cause(value: object) -> dict[str, Any] | None:
    """Return a recorded startup cause, or ``None`` when ``value`` is not one."""

    if not isinstance(value, dict) or set(value) != _CAUSE_FIELDS:
        return None
    error_type = value["type"]
    chain = value["chain"]
    if (
        not isinstance(error_type, str)
        or not error_type
        or not isinstance(value["message"], str)
        or not isinstance(value["traceback"], str)
        or not isinstance(chain, list)
        or not chain
        or len(chain) > _MAX_CHAIN_LINKS
    ):
        return None
    for link in chain:
        if (
            not isinstance(link, dict)
            or set(link) != _LINK_FIELDS
            or not isinstance(link["type"], str)
            or not link["type"]
            or not isinstance(link["message"], str)
        ):
            return None
    return {
        "type": error_type,
        "message": value["message"],
        "chain": [dict(link) for link in chain],
        "traceback": value["traceback"],
    }


def format_startup_cause(cause: dict[str, Any]) -> str:
    """Format a recorded cause as ``Type: message``."""

    message = cause.get("message")
    return f"{cause['type']}: {message}" if message else str(cause["type"])


def _bounded(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[: limit - len(_TRUNCATED)] + _TRUNCATED


def _bounded_traceback(exc: BaseException) -> str:
    lines = [
        _bounded(line, _MAX_MESSAGE_CHARACTERS) + "\n"
        for chunk in traceback.format_exception(exc)
        for line in chunk.splitlines()
    ]
    text = "".join(lines)
    if len(text) <= _MAX_TRACEBACK_CHARACTERS:
        return text
    budget = _MAX_TRACEBACK_CHARACTERS - len(_TRACEBACK_TRUNCATED)
    kept: list[str] = []
    for line in reversed(lines):
        if len(line) > budget:
            break
        kept.append(line)
        budget -= len(line)
    return _TRACEBACK_TRUNCATED + "".join(reversed(kept))
