"""Compile adapter-contributed plain functions into toolbox commands."""

from __future__ import annotations

import argparse
import inspect
import types
from importlib import metadata
from pathlib import Path
from typing import Any, Callable, Literal, Mapping, Union, get_args, get_origin, get_type_hints

from stackemic.packaging.distributions import ensure_entry_point_distribution_compatible

GROUP = "stackemic.adapter_commands"


def discover_command_groups() -> dict[str, Mapping[str, Callable[..., Any]]]:
    groups: dict[str, Mapping[str, Callable[..., Any]]] = {}
    for entry in metadata.entry_points(group=GROUP):
        ensure_entry_point_distribution_compatible(entry)
        if entry.name in groups:
            raise ValueError(f"duplicate toolbox group: {entry.name}")
        try:
            groups[entry.name] = entry.load()
        except Exception as exc:
            raise ImportError(f"Failed to load toolbox group '{entry.name}': {exc}") from exc
    return groups


def _argument_type(annotation: Any) -> tuple[type, tuple[str, ...] | None, bool]:
    nullable = False
    if get_origin(annotation) in (Union, types.UnionType):
        members = get_args(annotation)
        if len(members) != 2 or type(None) not in members:
            raise TypeError(f"unsupported toolbox parameter type: {annotation}")
        annotation = next(member for member in members if member is not type(None))
        nullable = True
    if get_origin(annotation) is list and get_args(annotation) == (str,):
        return list, None, nullable
    if get_origin(annotation) is Literal:
        values = get_args(annotation)
        if not values or any(type(value) is not str for value in values):
            raise TypeError(f"unsupported toolbox parameter type: {annotation}")
        return str, values, nullable
    if annotation not in (str, int, float, bool, Path):
        raise TypeError(f"unsupported toolbox parameter type: {annotation}")
    return annotation, None, nullable


def _compile(handler: Callable[..., Any]) -> list[tuple[str, dict[str, Any]]]:
    if not inspect.isfunction(handler):
        raise TypeError("toolbox handler must be a plain function")
    signature = inspect.signature(handler)
    try:
        hints = get_type_hints(handler)
    except (NameError, TypeError) as exc:
        raise TypeError(f"unsupported toolbox annotation: {exc}") from exc
    if any(
        parameter.kind in (inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD)
        for parameter in signature.parameters.values()
    ):
        raise TypeError("variadic toolbox args are unsupported")
    context = signature.parameters.get("context")
    if context is None or context.kind != inspect.Parameter.KEYWORD_ONLY:
        raise TypeError("toolbox handler requires keyword-only context")
    if context.default is not inspect.Parameter.empty:
        raise TypeError("toolbox context must be required")
    arguments: list[tuple[str, dict[str, Any]]] = []
    for name, parameter in signature.parameters.items():
        if name == "context":
            continue
        if name.startswith("_") or name in {"help", "command", "group", "context"}:
            raise ValueError(f"reserved toolbox parameter name: {name}")
        if parameter.kind not in (
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
            inspect.Parameter.KEYWORD_ONLY,
        ):
            raise TypeError(f"unsupported variadic or positional-only toolbox parameter: {name}")
        if name not in hints:
            raise TypeError(f"unannotated toolbox parameter: {name}")
        kind, choices, nullable = _argument_type(hints[name])
        optional = (
            parameter.default is not inspect.Parameter.empty
            or parameter.kind == inspect.Parameter.KEYWORD_ONLY
        )
        if (
            parameter.kind == inspect.Parameter.KEYWORD_ONLY
            and parameter.default is inspect.Parameter.empty
        ):
            optional = True
        if not optional and nullable:
            raise TypeError(f"nullable positional toolbox parameter: {name}")
        is_option = parameter.kind == inspect.Parameter.KEYWORD_ONLY
        flags: dict[str, Any] = {"dest": name} if is_option else {}
        if optional:
            if parameter.default is inspect.Parameter.empty:
                if is_option:
                    flags["required"] = True
            else:
                flags["default"] = parameter.default
                if not is_option:
                    flags["nargs"] = "?"
        if kind is list:
            if (
                is_option
                or optional
                or name != [key for key in signature.parameters if key != "context"][-1]
            ):
                raise TypeError(
                    "native toolbox tokens must be a final required positional argument"
                )
            flags["nargs"] = argparse.REMAINDER
        elif kind is bool:
            if not optional or parameter.default not in (True, False):
                raise TypeError(f"bool toolbox parameter needs a boolean default: {name}")
            flags["action"] = "store_false" if parameter.default else "store_true"
        elif kind is not list:
            flags["type"] = kind
            if choices is not None:
                flags["choices"] = choices
        arguments.append((f"--{name.replace('_', '-')}" if is_option else name, flags))
    return arguments


def mount_command_groups(
    parser: argparse.ArgumentParser,
    groups: Mapping[str, Mapping[str, Callable[..., Any]]],
    reserved_paths: tuple[tuple[str, ...], ...] = (),
) -> None:
    """Validate all contributions before mounting any argparse path."""
    compiled: list[tuple[str, str, Callable[..., Any], list[tuple[str, dict[str, Any]]]]] = []
    seen: set[tuple[str, str]] = set()
    for group, commands in groups.items():
        if (
            not isinstance(group, str)
            or not group.isidentifier()
            or group.startswith("_")
            or group == "core"
        ):
            raise ValueError(f"invalid toolbox group: {group}")
        if not isinstance(commands, Mapping):
            raise TypeError(f"toolbox group '{group}' must export a mapping")
        for name, handler in commands.items():
            path = (group, name)
            if not isinstance(name, str) or not name.isidentifier() or name.startswith("_"):
                raise ValueError(f"invalid toolbox command: {name}")
            if path in seen or path in reserved_paths or (group,) in reserved_paths:
                raise ValueError(f"duplicate or conflicting toolbox path: {path}")
            seen.add(path)
            compiled.append((group, name, handler, _compile(handler)))
    subparsers = parser.add_subparsers(dest="toolbox_group", required=True)
    for group in groups:
        group_parser = subparsers.add_parser(group)
        commands_parser = group_parser.add_subparsers(dest="toolbox_command", required=True)
        for _, name, handler, arguments in (item for item in compiled if item[0] == group):
            description = inspect.getdoc(handler)
            command_parser = commands_parser.add_parser(
                name, help=description, description=description
            )
            for argument, flags in arguments:
                command_parser.add_argument(argument, **flags)
            command_parser.set_defaults(_toolbox_handler=handler)


def dispatch_command(namespace: argparse.Namespace, context: Any) -> Any:
    handler = namespace._toolbox_handler
    arguments = inspect.signature(handler).parameters
    return handler(
        **{name: getattr(namespace, name) for name in arguments if name != "context"},
        context=context,
    )
