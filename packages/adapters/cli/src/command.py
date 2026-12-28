"""Application-local CLI command declarations and result values."""

from __future__ import annotations

import inspect
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from functools import partial
from typing import Any, Literal, get_type_hints


@dataclass(frozen=True)
class CliCommandResult:
    """Rendered local-command value paired with an explicit process exit code."""

    data: Any = None
    exit_code: int = 0

    def __post_init__(self) -> None:
        if isinstance(self.exit_code, bool) or not isinstance(self.exit_code, int):
            raise TypeError("CliCommandResult.exit_code must be an integer.")
        if self.exit_code < 0:
            raise ValueError("CliCommandResult.exit_code must not be negative.")


@dataclass(frozen=True)
class CompiledLocalCommand:
    path: tuple[str, ...]
    handler: Callable[..., Any]
    description: str | None
    output: Literal["json", "ndjson", "text"]
    tags: tuple[str, ...]
    read_only: bool


def _annotated_callable(handler: Callable[..., Any]) -> Callable[..., Any]:
    """Return the function, method, or class that holds the annotations of ``handler``."""

    while isinstance(handler, partial):
        handler = handler.func
    if inspect.isroutine(handler) or inspect.isclass(handler):
        return handler
    return type(handler).__call__


def compile_local_commands(commands: Mapping[str, Any] | None) -> tuple[CompiledLocalCommand, ...]:
    """Validate and snapshot commands declared by one CLI application module."""
    if commands is None:
        return ()
    if not isinstance(commands, Mapping):
        raise TypeError("commands must be a mapping from command paths to handlers.")
    compiled: list[CompiledLocalCommand] = []
    paths: set[tuple[str, ...]] = set()
    for raw_path, declaration in commands.items():
        if not isinstance(raw_path, str) or not raw_path or raw_path != raw_path.strip():
            raise ValueError("Command path must be a nonempty single-space-separated string.")
        path = tuple(raw_path.split(" "))
        if any(re.fullmatch(r"[a-z0-9][a-z0-9-]*", token) is None for token in path):
            raise ValueError(
                "Command path must contain lowercase shell-safe segments separated by single spaces."
            )
        if path in paths:
            raise ValueError(f"Duplicate CLI command path: {raw_path}.")
        paths.add(path)
        if isinstance(declaration, Mapping):
            unknown = set(declaration) - {"handler", "read_only", "output", "description", "tags"}
            if unknown:
                raise ValueError(f"Unknown CLI command options: {', '.join(sorted(unknown))}.")
            if "handler" not in declaration:
                raise ValueError("CLI command declaration requires handler.")
            options = dict(declaration)
            handler = options["handler"]
        else:
            options = {}
            handler = declaration
        if not callable(handler):
            raise TypeError("CLI command handler must be callable.")
        signature = inspect.signature(handler)
        unsupported = [
            p.name
            for p in signature.parameters.values()
            if p.kind
            in (
                inspect.Parameter.POSITIONAL_ONLY,
                inspect.Parameter.VAR_POSITIONAL,
                inspect.Parameter.VAR_KEYWORD,
            )
        ]
        if unsupported:
            raise TypeError(
                f"CLI command handler has unsupported parameters: {', '.join(unsupported)}."
            )
        try:
            get_type_hints(_annotated_callable(handler))
        except (NameError, TypeError, AttributeError) as exc:
            raise TypeError("CLI command handler has unresolved type annotations.") from exc
        read_only = options.get("read_only", False)
        if not isinstance(read_only, bool):
            raise TypeError("CLI command read_only must be a boolean.")
        output = options.get("output", "json")
        if output not in ("json", "ndjson", "text"):
            raise ValueError("CLI command output must be json, ndjson, or text.")
        description = options.get("description", inspect.getdoc(handler))
        if description is not None and not isinstance(description, str):
            raise TypeError("CLI command description must be a string or None.")
        tags = options.get("tags", ())
        if not isinstance(tags, (tuple, list)) or any(
            not isinstance(tag, str) or not tag.strip() for tag in tags
        ):
            raise TypeError("CLI command tags must be a tuple or list of nonempty strings.")
        compiled.append(
            CompiledLocalCommand(path, handler, description, output, tuple(tags), read_only)
        )
    return tuple(compiled)
