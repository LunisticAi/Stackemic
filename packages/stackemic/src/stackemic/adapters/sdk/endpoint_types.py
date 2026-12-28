"""Native Python types for managed endpoint dictionaries.

Every dictionary accepted by ``endpoints``, ``common``, and ``extend`` has a
``TypedDict`` here, so type checkers and language servers complete and flag
keys without extra tooling. The common types describe fields shared by every
adapter; the CLI and MCP types add each adapter's native fields.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, Literal, TypeAlias, TypedDict, TypeVar, Union

T = TypeVar("T")


class TextAppend(TypedDict):
    """Append text to the previous layer's value, joined by a blank line."""

    append: str


TextValue: TypeAlias = Union[str, TextAppend]
AccessValue: TypeAlias = Literal["inherit", "required", "public"]


class CommonArgumentFields(TypedDict, total=False):
    """Argument fields accepted by every adapter."""

    name: str
    description: TextValue | None
    default: Any
    hidden: bool
    default_factory: Any


class CliArgumentFields(CommonArgumentFields, total=False):
    """Common argument fields plus CLI parameter presentation."""

    flags: Sequence[str]
    positional: bool
    metavar: str
    envvar: str | Sequence[str]
    show_default: bool | str
    show_choices: bool
    show_envvar: bool
    prompt: bool | str
    confirmation_prompt: bool
    prompt_required: bool
    hide_input: bool
    is_flag: bool
    flag_value: Any
    count: bool
    allow_from_autoenv: bool
    case_sensitive: bool
    min: float
    max: float
    clamp: bool
    rich_help_panel: str


class _EndpointFields(TypedDict, total=False):
    name: str
    summary: TextValue
    description: TextValue
    tags: Sequence[str]
    enabled: bool
    access: AccessValue


class CommonEndpointFields(_EndpointFields, total=False):
    """Fields every adapter accepts; the only keys allowed inside ``common``."""

    arguments: Mapping[str, CommonArgumentFields]


class CliEndpointFields(_EndpointFields, total=False):
    """Common fields plus CLI-only fields; accepted by the CLI ``extend``."""

    arguments: Mapping[str, CliArgumentFields]
    command: str
    group: str
    output: Literal["json", "ndjson", "text"]
    run_in: Literal["worker", "service"]
    short_help: str
    cls: Any
    context_settings: Mapping[str, Any]
    epilog: str
    options_metavar: str
    add_help_option: bool
    no_args_is_help: bool
    hidden: bool
    deprecated: bool
    rich_help_panel: str


class McpComponentFields(_EndpointFields, total=False):
    """Fields of one MCP component dictionary (``tool``, ``resource``, ``prompt``)."""

    arguments: Mapping[str, CommonArgumentFields]
    tool_content: Mapping[str, Any]
    mime_type: str
    annotations: Mapping[str, Any]
    app: Mapping[str, Any]
    auth: Any
    icons: Sequence[Any]
    meta: Mapping[str, Any]
    output_schema: Mapping[str, Any] | None
    run_in_thread: bool
    serializer: Any
    task: Any
    timeout: float
    title: str
    version: str | int


class McpResourceFields(McpComponentFields, total=False):
    """Resource component fields, including the resource URI."""

    uri: str


class McpEndpointFields(_EndpointFields, total=False):
    """Common fields plus MCP-only fields; accepted by the MCP ``extend``."""

    arguments: Mapping[str, CommonArgumentFields]
    resource: str | McpResourceFields
    prompt: bool | McpComponentFields
    tool: bool | McpComponentFields
    mime_type: str
    tool_content: Mapping[str, Any]
    annotations: Mapping[str, Any]
    app: Mapping[str, Any]
    auth: Any
    icons: Sequence[Any]
    meta: Mapping[str, Any]
    output_schema: Mapping[str, Any] | None
    run_in_thread: bool
    serializer: Any
    task: Any
    timeout: float
    title: str
    version: str | int


EndpointSelection: TypeAlias = Union[
    str,
    Sequence[Union[str, Mapping[str, T]]],
    Mapping[str, T],
]
"""The exact grammar of ``endpoints`` with ``T`` as the option dictionary type."""

COMMON_ENDPOINT_FIELDS: frozenset[str] = frozenset(CommonEndpointFields.__annotations__)
COMMON_ARGUMENT_FIELDS: frozenset[str] = frozenset(CommonArgumentFields.__annotations__)
CLI_ENDPOINT_FIELDS: frozenset[str] = frozenset(CliEndpointFields.__annotations__)
MCP_ENDPOINT_FIELDS: frozenset[str] = frozenset(McpEndpointFields.__annotations__)

__all__ = [
    "CLI_ENDPOINT_FIELDS",
    "COMMON_ARGUMENT_FIELDS",
    "COMMON_ENDPOINT_FIELDS",
    "MCP_ENDPOINT_FIELDS",
    "AccessValue",
    "CliArgumentFields",
    "CliEndpointFields",
    "CommonArgumentFields",
    "CommonEndpointFields",
    "EndpointSelection",
    "McpComponentFields",
    "McpEndpointFields",
    "McpResourceFields",
    "TextAppend",
    "TextValue",
]
