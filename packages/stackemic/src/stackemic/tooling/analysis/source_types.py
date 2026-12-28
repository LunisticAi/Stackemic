"""Source-only DTOs used during Stackemic live file parsing."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Literal


@dataclass(frozen=True)
class SourceRange:
    path: Path
    start_line: int
    start_col: int
    end_line: int
    end_col: int


@dataclass(frozen=True)
class SourceExpression:
    kind: Literal["name", "string", "number", "dict", "list", "tuple", "set", "call", "unknown"]
    text: str
    value: object | None
    range: SourceRange


@dataclass(frozen=True)
class SourceBodyReference:
    kind: str
    name: str
    range: SourceRange
    owner_method: str
    # Attribute calls: the source text of each positional argument and the whole call.
    arguments: tuple[str | None, ...] = ()
    call_range: SourceRange | None = None


@dataclass(frozen=True)
class SourceMagic:
    name: str
    value: object | None
    range: SourceRange
    value_range: SourceRange | None


@dataclass(frozen=True)
class SourceDecoratorOption:
    name: str
    value: str | None
    range: SourceRange
    value_range: SourceRange
    # The value exactly as written, quotes included.
    source_text: str | None = None


@dataclass(frozen=True)
class SourceWatchTarget:
    """One watched path of ``@watch``: a file path, or a ``Folder(...)`` call, read from source.

    A value that is not a literal is ``None``.
    """

    name: str
    kind: Literal["file", "folder"]
    text: str
    range: SourceRange
    path: str | None = None
    location: str | None = "project"
    include: tuple[str, ...] | None = ()
    exclude: tuple[str, ...] | None = ()
    recursive: bool | None = True
    path_range: SourceRange | None = None
    include_ranges: tuple[SourceRange, ...] = ()
    exclude_ranges: tuple[SourceRange, ...] = ()


@dataclass(frozen=True)
class SourceDecorator:
    name: str
    args: tuple[str | None, ...]
    kwargs: tuple[tuple[str, str | None], ...]
    range: SourceRange | None = None
    name_range: SourceRange | None = None
    option_ranges: tuple[SourceDecoratorOption, ...] = ()
    route: str | None = None
    # The positional route literal, quotes included.
    route_range: SourceRange | None = None
    watch_targets: tuple[SourceWatchTarget, ...] = ()


@dataclass(frozen=True)
class SourceColumn:
    """Column facts read from `mapped_column(...)` or `Column(...)`."""

    column_type: str | None = None
    primary_key: bool = False
    unique: bool = False
    nullable: bool | None = None
    foreign_table: str | None = None


@dataclass(frozen=True)
class SourceField:
    name: str
    annotation: str | None
    line: int
    range: SourceRange
    annotation_range: SourceRange | None
    statement_end_line: int | None = None
    column: SourceColumn | None = None
    has_value: bool = False


@dataclass(frozen=True)
class SourceMethod:
    name: str
    args: tuple[str, ...]
    arg_annotations: tuple[tuple[str, str | None], ...]
    arg_defaults: tuple[tuple[str, str | None], ...]
    arg_ranges: tuple[SourceRange, ...]
    annotation_ranges: tuple[SourceRange | None, ...]
    returns: str | None
    decorators: tuple[SourceDecorator, ...]
    range: SourceRange
    body_references: tuple[SourceBodyReference, ...]
    model_name: str
    name_range: SourceRange | None = None
    # Line of the `:` that ends the signature.
    header_end_line: int | None = None
    # `name = Class(...)` assignments in the body, as (name, class).
    local_constructors: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class SourceModel:
    name: str
    bases: tuple[str, ...]
    fields: tuple[SourceField, ...]
    methods: tuple[SourceMethod, ...]
    magic: tuple[SourceMagic, ...]
    range: SourceRange | None
    path: Path
    is_constellation: bool = False
    is_factory_template: bool = False
    is_stack_surface: bool = False
    composed_models: tuple[str, ...] = ()
    name_range: SourceRange | None = None


@dataclass(frozen=True)
class SourceStackCall:
    name: str
    raw_arguments: tuple[SourceExpression, ...]
    plugin_arguments: tuple[SourceExpression, ...]
    keywords: tuple[tuple[str, object], ...]
    has_model_plugins: bool
    range: SourceRange
    name_range: SourceRange | None = None
    model_plugins_range: SourceRange | None = None


@dataclass(frozen=True)
class SourcePluginOption:
    plugin_name: str
    option_name: str
    range: SourceRange
    value_range: SourceRange
    call_range: SourceRange


@dataclass(frozen=True)
class SourcePlugin:
    name: str
    plugin_name: str | None
    required_options: tuple[str, ...]
    default_options: tuple[str, ...]
    optional_options: tuple[str, ...]
    path: Path


@dataclass(frozen=True)
class SourceImport:
    module: str
    name: str
    local_name: str
    level: int
    range: SourceRange


@dataclass(frozen=True)
class SourceDictionaryKey:
    name: str
    range: SourceRange


@dataclass(frozen=True)
class SourceEndpointDictionary:
    """One endpoint options dictionary literal passed to a builder accessor.

    ``adapter`` is ``cli`` for ``typer.application`` and ``mcp`` for
    ``fastmcp.server``; ``layer`` is the keyword that carried the literal.
    """

    adapter: Literal["cli", "mcp"]
    layer: Literal["endpoints", "common", "extend"]
    keys: tuple[SourceDictionaryKey, ...]
    range: SourceRange


@dataclass(frozen=True)
class SourceStringValue:
    """One string literal and its position."""

    value: str
    range: SourceRange


@dataclass(frozen=True)
class SourceMcpEndpoint:
    """One selector of a ``fastmcp.server`` call and the literal names its options set.

    ``components`` holds the ``tool``, ``prompt``, and ``resource`` keys that the options
    set to a value other than ``False``.
    """

    layer: Literal["endpoints", "common", "extend"]
    selector: str
    range: SourceRange
    name: SourceStringValue | None = None
    tool_name: SourceStringValue | None = None
    prompt_name: SourceStringValue | None = None
    components: frozenset[str] = frozenset()


@dataclass(frozen=True)
class SourceMcpServer:
    """One ``fastmcp.server(...)`` call.

    ``endpoints_literal`` is ``False`` when the selection is an expression that the
    analysis cannot read; ``endpoints_omitted`` means every route of the app.
    """

    range: SourceRange
    endpoints: tuple[SourceMcpEndpoint, ...] = ()
    endpoints_omitted: bool = False
    endpoints_literal: bool = True


@dataclass(frozen=True)
class SourceAppCall:
    """A `Stackemic(...)` application call."""

    range: SourceRange
    name_range: SourceRange
    stacks: tuple[str, ...] = ()
    stacks_range: SourceRange | None = None
    # The class name and its range for each `Plugin(...)` in `plugins=[...]`.
    plugins: tuple[tuple[str, SourceRange], ...] = ()


@dataclass(frozen=True)
class SourceIndex:
    path: Path
    models: tuple[SourceModel, ...]
    stack_calls: tuple[SourceStackCall, ...]
    plugins: tuple[SourcePlugin, ...]
    plugin_calls: tuple[tuple[str, tuple[str, ...], SourceRange], ...]
    # Classes in plugins=[...] without a call. The application makes the object.
    plugin_classes: tuple[tuple[str, SourceRange], ...]
    plugin_options: tuple[SourcePluginOption, ...] = ()
    imports: tuple[SourceImport, ...] = ()
    annotation_aliases: tuple[tuple[str, str], ...] = ()
    endpoint_dictionaries: tuple[SourceEndpointDictionary, ...] = ()
    app_calls: tuple[SourceAppCall, ...] = ()
    mcp_servers: tuple[SourceMcpServer, ...] = ()


__all__ = [
    "SourceAppCall",
    "SourceColumn",
    "SourceRange",
    "SourceExpression",
    "SourceBodyReference",
    "SourceMagic",
    "SourceDecoratorOption",
    "SourceDecorator",
    "SourceField",
    "SourceMethod",
    "SourceModel",
    "SourceStackCall",
    "SourcePluginOption",
    "SourcePlugin",
    "SourceImport",
    "SourceDictionaryKey",
    "SourceEndpointDictionary",
    "SourceMcpEndpoint",
    "SourceMcpServer",
    "SourceStringValue",
    "SourceIndex",
]
