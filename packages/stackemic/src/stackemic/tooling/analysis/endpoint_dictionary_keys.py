"""Allowed keys and hover text for endpoint dictionaries in builder calls."""

from __future__ import annotations

from stackemic.adapters.sdk.endpoint_types import (
    CLI_ENDPOINT_FIELDS,
    COMMON_ENDPOINT_FIELDS,
    MCP_ENDPOINT_FIELDS,
)

from .source_types import SourceEndpointDictionary, SourceIndex

ENDPOINT_KEY_DOCUMENTATION: dict[str, str] = {
    "name": (
        "Non-empty lowercase dotted logical name shared by every adapter. The CLI reads "
        "each dot as a command level; MCP publishes each dot and hyphen as `_`."
    ),
    "summary": 'Summary override. A string replaces; `{"append": text}` extends the previous layer.',
    "description": 'Description override. A string replaces; `{"append": text}` extends the previous layer.',
    "tags": "Tags appended to the inherited tags with stable deduplication.",
    "enabled": "`False` removes invocation from this transport and keeps a disabled catalog entry.",
    "access": "`inherit`, `required`, or `public`; the last layer wins.",
    "arguments": "Argument overrides keyed by the original endpoint parameter name.",
    "command": "CLI-only space-separated command path that overrides the logical name.",
    "group": "CLI-only category string for Stackemic catalog metadata.",
    "output": "CLI-only output format: `json`, `ndjson`, or `text`.",
    "run_in": "CLI-only process that runs the endpoint of an installed command: `worker` "
    "(default) or `service`.",
    "short_help": "CLI-only compact help string; omission uses the endpoint summary.",
    "cls": "Native Typer command class.",
    "context_settings": "Native Typer context settings for this command.",
    "epilog": "Native Typer epilog text for this command.",
    "options_metavar": "Native Typer options metavar for this command.",
    "add_help_option": "Native Typer flag; `False` disables this command's `--help`.",
    "no_args_is_help": "Native Typer flag; `True` shows help when the command gets no arguments.",
    "hidden": "Native Typer flag that hides the command from help.",
    "deprecated": "Native Typer flag that marks the command deprecated.",
    "rich_help_panel": "Native Typer rich help panel for this command.",
    "resource": "MCP-only resource URI; `{argument}` placeholders publish a resource template.",
    "prompt": "MCP-only: `True` publishes a managed prompt instead of the default tool.",
    "tool": "MCP-only: `True` keeps an active tool beside a resource or prompt.",
    "mime_type": "MCP-only resource content type.",
    "tool_content": "MCP-only tool output policy override; requires an active tool.",
    "annotations": "Native FastMCP annotations for the component.",
    "app": "Native FastMCP app metadata for the component.",
    "auth": "Native FastMCP auth check for the component.",
    "icons": "Native FastMCP icons for the component.",
    "meta": "Native FastMCP plain-data metadata for the component.",
    "output_schema": "Native FastMCP output schema; `None` disables inference.",
    "run_in_thread": "Native FastMCP flag to run a synchronous component in a thread.",
    "serializer": "Native FastMCP result serializer.",
    "task": "Native FastMCP task configuration.",
    "timeout": "Native FastMCP timeout for the component.",
    "title": "Native FastMCP display label, separate from the generated name.",
    "version": "Native FastMCP component version.",
}

_ADAPTER_FIELDS = {"cli": CLI_ENDPOINT_FIELDS, "mcp": MCP_ENDPOINT_FIELDS}


def allowed_endpoint_keys(dictionary: SourceEndpointDictionary) -> frozenset[str]:
    """Keys the builder accepts in this dictionary: common only inside ``common``."""

    if dictionary.layer == "common":
        return COMMON_ENDPOINT_FIELDS
    return _ADAPTER_FIELDS[dictionary.adapter]


def completion_dictionary_at(
    source: SourceIndex, line: int, character: int
) -> SourceEndpointDictionary | None:
    """The ``common`` or ``extend`` dictionary literal that contains the position."""

    for dictionary in source.endpoint_dictionaries:
        if dictionary.layer == "endpoints":
            continue
        rng = dictionary.range
        if (line, character) < (rng.start_line - 1, rng.start_col):
            continue
        if (line, character) > (rng.end_line - 1, rng.end_col):
            continue
        return dictionary
    return None
