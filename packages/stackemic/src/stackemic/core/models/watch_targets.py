"""Folder declarations and the identities of file and folder watchers."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from functools import lru_cache
from typing import Any, Literal

_MISSING = ("hold", "empty")
_SCOPES = ("local", "network")
_OVERLAPS = ("warn", "error")


def _segment_regex(segment: str) -> str:
    out: list[str] = []
    index = 0
    while index < len(segment):
        char = segment[index]
        if char == "*":
            out.append("[^/]*")
        elif char == "?":
            out.append("[^/]")
        elif char == "[":
            close = segment.find("]", index + 2)
            if close == -1:
                raise ValueError(f"Glob has an unclosed '[': {segment!r}")
            body = segment[index + 1 : close]
            negate = body.startswith("!")
            if negate:
                body = body[1:]
            body = body.replace("\\", "\\\\")
            out.append(f"[{'^' if negate else ''}{body}]")
            index = close
        else:
            out.append(re.escape(char))
        index += 1
    return "".join(out)


@lru_cache(maxsize=1024)
def compile_glob(pattern: str) -> re.Pattern[str]:
    """Compile a folder glob to a regular expression over ``/`` separated paths.

    ``**`` as a whole segment matches zero or more segments, ``*`` matches inside one
    segment, ``?`` one character, and ``[...]`` a character class.
    """
    if not isinstance(pattern, str) or not pattern:
        raise ValueError("Glob must be a non-empty string.")
    if pattern.startswith("/"):
        raise ValueError(f"Glob must be relative: {pattern!r}")
    segments = pattern.split("/")
    for segment in segments:
        if segment in {"", ".", ".."}:
            raise ValueError(f"Glob has an empty, '.', or '..' segment: {pattern!r}")
    out: list[str] = []
    last = len(segments) - 1
    for position, segment in enumerate(segments):
        if segment == "**":
            out.append("(?:[^/]+/)*" if position < last else "(?:[^/]+(?:/[^/]+)*)?")
            continue
        out.append(_segment_regex(segment) + ("/" if position < last else ""))
    try:
        return re.compile("^" + "".join(out) + "$")
    except re.error as error:
        raise ValueError(f"Invalid glob {pattern!r}: {error}") from error


def _globs(value: str | tuple[str, ...] | list[str]) -> tuple[str, ...]:
    if isinstance(value, str):
        return (value,)
    return tuple(value)


@dataclass(frozen=True)
class Folder:
    """A folder below a files location, watched as one batched change set.

    With ``recursive=False``, only the direct files are watched, and no subfolder is opened.
    """

    path: str = ""
    location: str = "project"
    include: tuple[str, ...] = ("**",)
    exclude: tuple[str, ...] = ()
    poll_interval: float = 1.0
    settle_seconds: float = 0.5
    max_settle_seconds: float = 10.0
    max_entries: int = 10_000
    missing: Literal["hold", "empty"] = "hold"
    tenant: str | None | Literal["current"] = "current"
    scope: Literal["local", "network"] = "local"
    overlap: Literal["warn", "error"] = "warn"
    recursive: bool = True

    def __post_init__(self) -> None:
        # Imported here: the files package imports the decorators that import this module.
        from stackemic.files.paths import relative_parts, tenant_parts

        relative_parts(self.path, allow_empty=True)
        if not isinstance(self.location, str) or not self.location:
            raise ValueError("Folder.location must be a non-empty string.")
        include = _globs(self.include)
        exclude = _globs(self.exclude)
        if not include:
            raise ValueError("Folder.include needs at least one glob.")
        for pattern in (*include, *exclude):
            compile_glob(pattern)
        object.__setattr__(self, "include", include)
        object.__setattr__(self, "exclude", exclude)
        if not self.poll_interval > 0:
            raise ValueError("Folder.poll_interval must be greater than 0.")
        if not self.settle_seconds >= 0:
            raise ValueError("Folder.settle_seconds must be 0 or more.")
        if not self.max_settle_seconds >= self.settle_seconds:
            raise ValueError("Folder.max_settle_seconds must not be less than settle_seconds.")
        if not isinstance(self.max_entries, int) or self.max_entries < 1:
            raise ValueError("Folder.max_entries must be an integer of 1 or more.")
        if self.missing not in _MISSING:
            raise ValueError(f"Folder.missing must be one of {_MISSING}.")
        if self.scope not in _SCOPES:
            raise ValueError(f"Folder.scope must be one of {_SCOPES}.")
        if self.overlap not in _OVERLAPS:
            raise ValueError(f"Folder.overlap must be one of {_OVERLAPS}.")
        if not isinstance(self.recursive, bool):
            raise TypeError("Folder.recursive must be a bool.")
        if isinstance(self.tenant, str):
            if self.tenant != "current":
                tenant_parts(self.tenant)
        elif self.tenant is not None:
            raise TypeError("Folder.tenant must be a str, None, or 'current'.")

    def to_dict(self) -> dict[str, Any]:
        """The declaration as plain data, for the config graph and its hash."""
        return asdict(self)


def folder_selects(folder: Folder, relative_path: str) -> bool:
    """Whether a path relative to the folder is selected by its include and exclude globs."""
    if not any(compile_glob(pattern).match(relative_path) for pattern in folder.include):
        return False
    return not any(compile_glob(pattern).match(relative_path) for pattern in folder.exclude)


def watcher_registry_key(
    application_id: str | None,
    owner_model_id: str,
    method_name: str,
    watcher_name: str,
) -> str:
    return f"{application_id or 'root'}/{owner_model_id}.{method_name}:{watcher_name}"


def watcher_namespace_key(application_id: str | None, namespace: str, watcher_name: str) -> str:
    return f"{application_id or 'root'}/{namespace}:{watcher_name}"


def dynamic_target_id(application_id: str | None, call: Any, payload: Any) -> str:
    """The callback identity of a dynamic watcher: its application, callable, and payload.

    Two dynamic folder watchers with the same identity run the same work, so the registry
    shares one subscription between them and reports their overlaps.
    """
    owner = f"{getattr(call, '__module__', '?')}.{getattr(call, '__qualname__', repr(call))}"
    if payload is None:
        data = "{}"
    elif isinstance(payload, Mapping):
        data = json.dumps(payload, sort_keys=True, default=repr)
    else:
        data = (
            f"callable:{getattr(payload, '__module__', '?')}."
            f"{getattr(payload, '__qualname__', repr(payload))}"
        )
    return f"{application_id or 'root'}/{owner}|{data}"


__all__ = [
    "Folder",
    "compile_glob",
    "dynamic_target_id",
    "folder_selects",
    "watcher_namespace_key",
    "watcher_registry_key",
]
