"""CLI flat endpoint option compilation.

Compiles one authored flat endpoint dictionary for the CLI surface: common
endpoint and argument fields keep their shared SDK semantics, while CLI-only
fields (``command``, ``group``, ``output``, ``run_in``, ``short_help``, and
safe native command keywords) are validated and compiled here. Parameter
presentation lives inside ``arguments`` beside the common argument fields as
``flags``, ``positional``, and safe native parameter keywords. Endpoint
authors pass plain dictionaries; Typer ``Option``/``Argument`` objects are
constructed by the adapter, never accepted from callers.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any

_OUTPUT_FORMATS = frozenset({"json", "ndjson", "text"})

# Where the endpoint of an installed command runs: the CLI worker process that
# parses the command, or the runtime service that owns the application.
_RUN_IN_VALUES = frozenset({"worker", "service"})

# CLI-only presentation fields authored directly on the endpoint dictionary.
# ``command`` is the explicit CLI-only command-path override; ``name`` stays
# the transport-independent logical name owned by the common definition.
_CLI_ONLY_FIELDS = frozenset({"command", "group", "output", "run_in", "short_help"})

# Safe native command keywords: the Typer command signature minus
# framework-owned fields (``name``, ``help``, ``short_help`` are compiled
# CLI/common fields) and minus dictionary-contract fields. Flattening must
# not widen native execution authority.
_SAFE_COMMAND_NATIVE_OPTIONS = frozenset(
    {
        "cls",
        "context_settings",
        "epilog",
        "options_metavar",
        "add_help_option",
        "no_args_is_help",
        "hidden",
        "deprecated",
        "rich_help_panel",
    }
)

# Accepted beside the SDK common fields by resolve_endpoint_definitions.
CLI_EXTENSION_FIELDS = frozenset(_CLI_ONLY_FIELDS | _SAFE_COMMAND_NATIVE_OPTIONS)

# Retired nested-grammar parameter fields rejected with direct corrections.
_RETIRED_PARAMETER_GUIDANCE = {
    "kind": "use 'flags' or 'positional' for parameter presentation",
    "param_decls": "use 'flags' for explicit parameter flags",
    "native_options": (
        "author native parameter keywords directly beside the common argument fields"
    ),
    "help": "use the common 'description' field for argument help",
}

# Native parameter keywords that would bypass the resolved argument contract.
_RESERVED_PARAMETER_NATIVE_OPTIONS = frozenset({"parser", "click_type", "type", "callback"})

# Safe native parameter keywords: plain-data Typer Option/Argument keywords.
# Binding-owned fields (``default``, ``default_factory``, ``hidden``),
# ``help`` mapped from ``description``, flag declarations replaced by
# ``flags``, and callable-accepting options are not authorable.
_SAFE_PARAMETER_NATIVE_OPTIONS = frozenset(
    {
        "metavar",
        "envvar",
        "show_default",
        "show_choices",
        "show_envvar",
        "prompt",
        "confirmation_prompt",
        "prompt_required",
        "hide_input",
        "is_flag",
        "flag_value",
        "count",
        "allow_from_autoenv",
        "case_sensitive",
        "min",
        "max",
        "clamp",
        "rich_help_panel",
    }
)

_PARAMETER_CLI_FIELDS = frozenset({"flags", "positional"}) | _SAFE_PARAMETER_NATIVE_OPTIONS


@dataclass(frozen=True)
class ResolvedCliParameterOptions:
    """Compiled native presentation for one endpoint parameter (internal).

    ``kind`` and ``param_decls`` are compiled from the authored ``flags`` and
    ``positional`` fields; ``kind=None`` preserves the adapter's inference
    from the endpoint path. These are compiled records, not authoring paths.
    """

    name: str
    kind: str | None
    param_decls: tuple[str, ...] | None
    native_options: Mapping[str, Any]


@dataclass(frozen=True)
class ResolvedCliOptions:
    """Compiled flat CLI options for one endpoint.

    ``command`` is the CLI-only command-path override; ``name`` remains the
    transport-independent logical name owned by the common definition.
    ``arguments`` is the common argument-options view handed to the shared
    SDK resolver; ``native_options`` and ``parameters`` are internal
    compiled records, not accepted authoring paths.
    """

    command: str | None
    group: str | None
    output: str | None
    run_in: str | None
    short_help: str | None
    arguments: Mapping[str, Any]
    native_options: Mapping[str, Any]
    parameters: Mapping[str, ResolvedCliParameterOptions]


def resolve_cli_options(
    definition: Mapping[str, Any] | None,
    *,
    surface_name: str,
    selector: str | None = None,
) -> ResolvedCliOptions:
    """Compile one endpoint's flat CLI options from the authored definition."""

    context = str(selector or "<unknown>")
    if definition is None:
        definition = {}
    if not isinstance(definition, Mapping):
        raise TypeError(
            f"CLI surface {surface_name!r} endpoint {context!r} definition must map to a "
            f"dictionary of options, not {type(definition).__name__}."
        )
    if "adapters" in definition:
        raise TypeError(
            f"CLI surface {surface_name!r} endpoint {context!r} uses the removed nested "
            "'adapters' grammar; author common and CLI options directly on the endpoint "
            "dictionary."
        )

    command = _validate_command_path(definition.get("command"), surface_name, context)
    output = definition.get("output")
    if output is not None and output not in _OUTPUT_FORMATS:
        raise ValueError("CLI command output must be 'json', 'ndjson', or 'text'.")

    run_in = definition.get("run_in")
    if "run_in" in definition:
        validate_run_in(run_in, f"CLI surface {surface_name!r} endpoint {context!r}")

    short_help = definition.get("short_help")
    if short_help is not None and not isinstance(short_help, str):
        raise TypeError(
            f"CLI surface {surface_name!r} endpoint {context!r} short_help must be a "
            f"string, not {type(short_help).__name__}."
        )

    group = definition.get("group")
    if group is not None and not isinstance(group, str):
        raise TypeError(
            f"CLI surface {surface_name!r} endpoint {context!r} group must be a string, "
            f"not {type(group).__name__}."
        )

    native_options = {
        key: definition[key] for key in _SAFE_COMMAND_NATIVE_OPTIONS if key in definition
    }
    arguments, parameters = _resolve_argument_options(
        definition.get("arguments"), surface_name, context
    )
    return ResolvedCliOptions(
        command=command,
        group=group,
        output=output,
        run_in=run_in,
        short_help=short_help,
        arguments=arguments,
        native_options=MappingProxyType(native_options),
        parameters=parameters,
    )


def validate_run_in(value: Any, owner: str) -> None:
    """Refuse a ``run_in`` value that names no process."""

    if value not in _RUN_IN_VALUES:
        raise ValueError(f"{owner} run_in must be 'worker' or 'service', not {value!r}.")


def _validate_command_path(command: Any, surface_name: str, context: str) -> str | None:
    if command is None:
        return None
    if not isinstance(command, str):
        raise TypeError(
            f"CLI surface {surface_name!r} endpoint {context!r} command must be a string, "
            f"not {type(command).__name__}."
        )
    if not command.split():
        raise ValueError(
            f"CLI surface {surface_name!r} endpoint {context!r} command must be a non-empty "
            "space-separated command path."
        )
    return command


def _resolve_argument_options(
    raw: Any, surface_name: str, context: str
) -> tuple[Mapping[str, Any], Mapping[str, ResolvedCliParameterOptions]]:
    """Split authored argument options into common and CLI presentation.

    Common argument fields stay in the returned view for the shared SDK
    resolver; ``flags``, ``positional``, and safe native parameter keywords
    compile into the CLI presentation records.
    """

    if raw is None:
        return MappingProxyType({}), MappingProxyType({})
    if not isinstance(raw, Mapping):
        raise TypeError(
            f"CLI surface {surface_name!r} endpoint {context!r} arguments must be a "
            f"dictionary keyed by endpoint parameter, not {type(raw).__name__}."
        )
    common: dict[str, dict[str, Any]] = {}
    resolved: dict[str, ResolvedCliParameterOptions] = {}
    for name, options in raw.items():
        if not isinstance(name, str) or not name:
            raise TypeError(
                f"CLI surface {surface_name!r} endpoint {context!r} argument names must be "
                "non-empty strings."
            )
        if not isinstance(options, Mapping):
            raise TypeError(
                f"CLI surface {surface_name!r} endpoint {context!r} argument {name!r} must "
                f"map to a dictionary of options, not {type(options).__name__}."
            )
        for key in options:
            if key in _RETIRED_PARAMETER_GUIDANCE:
                raise TypeError(
                    f"CLI surface {surface_name!r} endpoint {context!r} argument {name!r} "
                    f"cannot use {key!r}: {_RETIRED_PARAMETER_GUIDANCE[key]}."
                )
            if key in _RESERVED_PARAMETER_NATIVE_OPTIONS:
                raise TypeError(
                    f"CLI surface {surface_name!r} endpoint {context!r} argument {name!r} "
                    f"cannot use {key!r}: native parameter keywords cannot bypass the "
                    "resolved argument contract."
                )
        flags = _resolve_flags(options.get("flags"), name, surface_name, context)
        positional = options.get("positional")
        if positional is not None and not isinstance(positional, bool):
            raise TypeError(
                f"CLI surface {surface_name!r} endpoint {context!r} argument {name!r} "
                f"positional must be a boolean, not {type(positional).__name__}."
            )
        if flags is not None and positional is True:
            raise ValueError(
                f"CLI surface {surface_name!r} endpoint {context!r} argument {name!r} cannot "
                "combine 'flags' with 'positional': flags imply option presentation."
            )
        if flags is not None:
            kind: str | None = "option"
        elif positional is True:
            kind = "argument"
        else:
            kind = None
        native_options = {
            key: options[key] for key in _SAFE_PARAMETER_NATIVE_OPTIONS if key in options
        }
        common[name] = {
            key: value for key, value in options.items() if key not in _PARAMETER_CLI_FIELDS
        }
        if not _PARAMETER_CLI_FIELDS.intersection(options):
            # Common-only overrides need no CLI presentation record.
            continue
        resolved[name] = ResolvedCliParameterOptions(
            name=name,
            kind=kind,
            param_decls=flags,
            native_options=MappingProxyType(native_options),
        )
    _reject_flag_conflicts(resolved, surface_name, context)
    return MappingProxyType(common), MappingProxyType(resolved)


def _resolve_flags(raw: Any, name: str, surface_name: str, context: str) -> tuple[str, ...] | None:
    if raw is None:
        return None
    if not isinstance(raw, (list, tuple)) or not raw:
        raise TypeError(
            f"CLI surface {surface_name!r} endpoint {context!r} argument {name!r} flags must "
            "be a non-empty list of flag strings."
        )
    flags: list[str] = []
    for flag in raw:
        if not isinstance(flag, str) or not flag.strip():
            raise TypeError(
                f"CLI surface {surface_name!r} endpoint {context!r} argument {name!r} flags "
                "must contain non-empty flag strings."
            )
        flags.append(flag)
    return tuple(flags)


def _reject_flag_conflicts(
    parameters: Mapping[str, ResolvedCliParameterOptions],
    surface_name: str,
    context: str,
) -> None:
    owners: dict[str, str] = {}
    for name, parameter in parameters.items():
        for decl in parameter.param_decls or ():
            flag = decl.strip()
            if flag == "--output":
                raise ValueError(
                    f"CLI surface {surface_name!r} endpoint {context!r} argument {name!r} "
                    "flag '--output' collides with the framework-owned output option."
                )
            if flag in owners:
                raise ValueError(
                    f"CLI surface {surface_name!r} endpoint {context!r} flag {flag!r} is "
                    f"declared by both argument {owners[flag]!r} and argument {name!r}."
                )
            owners[flag] = name


__all__ = [
    "CLI_EXTENSION_FIELDS",
    "ResolvedCliOptions",
    "ResolvedCliParameterOptions",
    "resolve_cli_options",
    "validate_run_in",
]
