"""The typed endpoint dictionaries stay aligned with the runtime field sets."""

from __future__ import annotations

from stackemic.adapters.cli.projection.options import CLI_EXTENSION_FIELDS
from stackemic.adapters.fastmcp.projection.options import (
    COMMON_ROLE_FIELDS,
    MCP_EXTENSION_FIELDS,
)
from stackemic.adapters.sdk.endpoint_arguments import _ARGUMENT_FIELDS
from stackemic.adapters.sdk.endpoint_types import (
    COMMON_ARGUMENT_FIELDS,
    COMMON_ENDPOINT_FIELDS,
    CliEndpointFields,
    McpEndpointFields,
)


def test_typed_dict_keys_match_extension_fields():
    common = COMMON_ENDPOINT_FIELDS
    assert common == COMMON_ROLE_FIELDS
    assert set(CliEndpointFields.__annotations__) - common == CLI_EXTENSION_FIELDS
    assert set(McpEndpointFields.__annotations__) - common == MCP_EXTENSION_FIELDS


def test_common_argument_keys_match_resolver_fields():
    assert COMMON_ARGUMENT_FIELDS == _ARGUMENT_FIELDS
