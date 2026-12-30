"""Documentation from committed Typer applications and their native Click trees."""

from __future__ import annotations

import datetime
import shlex
import typing
import uuid
from collections.abc import Iterator
from enum import Enum
from pathlib import Path
from typing import Any

from stackemic.adapters.sdk import (
    AdapterDocumentationContribution,
    AdapterDocumentationResult,
    adapter_documentation_id,
    snapshot_adapter_json,
    validate_adapter_documentation,
)
from typer.core import TyperGroup, TyperOption
from typer.main import get_command

PACKAGE_REQUIREMENTS = [
    {"distribution": "stackemic-core", "version_specifier": ">=0.3,<0.4"},
    {"distribution": "typer", "version_specifier": ">=0.29.1,<1"},
    {"distribution": "rich", "version_specifier": ">=15.0.0,<16"},
]


def create_documentation(ctx: Any, bundle: Any) -> AdapterDocumentationContribution:
    def project(context: Any) -> AdapterDocumentationResult:
        applications = dict(bundle.applications)
        mappings = {name: tuple(items) for name, items in bundle.application_mappings.items()}
        locals_by_app = {
            name: tuple(items) for name, items in bundle.application_native_commands.items()
        }
        surfaces, entities = [], []
        for name, app in sorted(applications.items()):
            native = get_command(app)
            commands = dict(_commands(native))
            managed = {tuple(m.command): m for m in mappings[name] if m.enabled}
            local = {tuple(command.path): command for command in locals_by_app[name]}
            surface_id = adapter_documentation_id(ctx.output_name, name)
            prefix = app.info.name or name
            surface_entities = []
            for path in sorted(set(managed) | set(local)):
                command = commands[path]
                mapping = managed.get(path)
                parameters = [_parameter(p) for p in command.params]
                entity_id = adapter_documentation_id(
                    ctx.output_name, name, "cli.command", adapter_documentation_id(*path)
                )
                requirements = [
                    _requirement(
                        ctx,
                        name,
                        "argument:" + p["name"],
                        "configuration",
                        p["name"],
                        "Supply this required command parameter.",
                        "unknown",
                        True,
                    )
                    for p in parameters
                    if p["required"]
                ]
                surface_entities.append(entity_id)
                output = mapping.output if mapping is not None else local[path].output
                entities.append(
                    {
                        "id": entity_id,
                        "surface_id": surface_id,
                        "route_id": mapping.route_spec.id if mapping is not None else None,
                        "kind": "cli.command",
                        "origin": "endpoint" if mapping is not None else "native-local",
                        "name": " ".join(path),
                        "title": command.short_help,
                        "description": command.help or "",
                        "enabled": True,
                        "requirements": requirements,
                        "input_schema": None,
                        "output_schema": None,
                        "schema_source": "none",
                        "native_contract": {
                            "path": list(path),
                            "help": command.help,
                            "parameters": parameters,
                            "output_format": output,
                        },
                        "examples": [_example(prefix, path, parameters)],
                    }
                )
            surfaces.append(
                {
                    "id": surface_id,
                    "name": name,
                    "interface": "CLI",
                    "description": native.help or f"Named Typer application {name}.",
                    "status": "configured",
                    "transports": [
                        {
                            "kind": "cli",
                            "path": None,
                            "url_template": None,
                            "command_template": prefix,
                        }
                    ],
                    "requirements": [
                        _requirement(
                            ctx,
                            name,
                            "application",
                            "configuration",
                            "Named application",
                            f"Application {name} uses command prefix {prefix}.",
                            "satisfied",
                            True,
                        ),
                        _requirement(
                            ctx,
                            name,
                            "launcher",
                            "configuration",
                            "CLI launcher",
                            "Install or configure the application launcher for this command prefix.",
                            "unknown",
                            True,
                        ),
                        _requirement(
                            ctx,
                            name,
                            "access",
                            "capability",
                            "Endpoint access",
                            "Managed commands use endpoint access policies; local commands execute their registered callback. Request-time access is not established by documentation.",
                            "unknown",
                            True,
                        ),
                    ],
                    "entity_ids": surface_entities,
                }
            )
        document = {
            "version": 1,
            "output_name": ctx.output_name,
            "adapter_name": ctx.adapter_name,
            "title": "Typer CLI",
            "description": "Effective native commands in Stackemic-managed Typer applications.",
            "status": "configured" if surfaces else "unconfigured",
            "catalog_scope": "managed",
            "packages": PACKAGE_REQUIREMENTS,
            "requirements": [],
            "surfaces": surfaces,
            "entities": entities,
        }
        return AdapterDocumentationResult(
            validate_adapter_documentation(
                document,
                output_name=ctx.output_name,
                adapter_name=ctx.adapter_name,
                route_endpoint_ids=context.route_endpoint_ids,
                plugin_ids=context.plugin_applications,
            )
        )

    return AdapterDocumentationContribution(project)


def _commands(command: Any, path: tuple[str, ...] = ()) -> Iterator[tuple[tuple[str, ...], Any]]:
    if isinstance(command, TyperGroup):
        for name, child in sorted(command.commands.items()):
            yield from _commands(child, (*path, name))
    else:
        yield path, command


def _native_value(value: Any) -> Any:
    if isinstance(value, Enum):
        value = value.value
    if isinstance(value, Path):
        value = str(value)
    if isinstance(value, (tuple, list)):
        value = [_native_value(item) for item in value]
    return snapshot_adapter_json(value)


_TYPE_NAMES = {
    bool: "boolean",
    int: "integer",
    float: "float",
    str: "text",
    uuid.UUID: "uuid",
    datetime.datetime: "datetime",
    Path: "path",
}


def _type_name(descriptor: Any) -> str:
    """Name one Typer parameter type with the Click-style labels of the contract."""

    if descriptor.is_choice:
        return "choice"
    if descriptor.is_file:
        return "filename"
    annotation = descriptor.annotation
    if typing.get_origin(annotation) in (list, tuple):
        arguments = typing.get_args(annotation)
        annotation = arguments[0] if arguments else str
    return _TYPE_NAMES.get(annotation, getattr(annotation, "__name__", str(annotation)).lower())


def _parameter(parameter: Any) -> dict[str, Any]:
    dynamic = callable(parameter.default)
    descriptor = parameter.type_descriptor
    native_choices = descriptor.choices if descriptor.is_choice else None
    choices = (
        [getattr(item, "value", item) for item in native_choices]
        if native_choices is not None
        else None
    )
    return {
        "name": parameter.name,
        "kind": "option" if isinstance(parameter, TyperOption) else "argument",
        "opts": list(parameter.opts),
        "secondary_opts": list(parameter.secondary_opts),
        "required": parameter.required,
        "nargs": parameter.nargs,
        "multiple": parameter.multiple,
        "is_flag": parameter.is_flag if isinstance(parameter, TyperOption) else False,
        "type": _type_name(descriptor),
        "choices": _native_value(choices),
        "default": None if dynamic else _native_value(parameter.default),
        "default_is_dynamic": dynamic,
        "help": getattr(parameter, "help", None),
    }


def _example(
    prefix: str, path: tuple[str, ...], parameters: list[dict[str, Any]]
) -> dict[str, Any]:
    parts = [shlex.quote(prefix), *(shlex.quote(token) for token in path)]
    placeholders = []
    for parameter in parameters:
        if not parameter["required"]:
            continue
        if parameter["kind"] == "option":
            parts.append(parameter["opts"][0])
        if not parameter["is_flag"]:
            count = max(1, parameter["nargs"])
            for index in range(count):
                name = parameter["name"] if count == 1 else f"{parameter['name']}_{index + 1}"
                placeholders.append(name)
                parts.append("{" + name + "}")
    return {
        "title": "Command template",
        "language": "bash",
        "code": " ".join(parts),
        "placeholders": placeholders,
    }


def _requirement(
    ctx: Any,
    surface: str,
    key: str,
    kind: str,
    title: str,
    description: str,
    status: str,
    required: bool,
) -> dict[str, Any]:
    return {
        "id": adapter_documentation_id(ctx.output_name, surface, key),
        "kind": kind,
        "title": title,
        "description": description,
        "required": required,
        "status": status,
        "evidence": "Registered application." if status == "satisfied" else None,
        "remediation": None if status == "satisfied" else description,
        "plugin_ids": [],
    }
