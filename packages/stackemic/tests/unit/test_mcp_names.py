"""The portable MCP name rule shared by the FastMCP adapter and the editor analysis."""

from __future__ import annotations

import re

import pytest
from stackemic.adapters.sdk.mcp_names import (
    MCP_NAME_MAX_LENGTH,
    MCP_SERVER_KEY_MAX_LENGTH,
    mcp_name,
    mcp_name_problem,
    mcp_server_key_problem,
)

# The strictest rule of the common MCP clients and model APIs for a full tool name.
_CLIENT_TOOL_NAME = re.compile(r"[a-zA-Z0-9_-]{1,64}")


@pytest.mark.parametrize(
    ("owner", "method_name", "expected"),
    (
        ("Trees", "create_tree", "trees_create_tree"),
        ("UserProfile", "get-report", "userprofile_get_report"),
        ("user.profile", "get.report", "user_profile_get_report"),
        ("User Profile", "Get Report", "user_profile_get_report"),
        ("", None, "route_route"),
        ("__Weird__", "--x--", "weird_x"),
    ),
)
def test_default_name_joins_owner_and_method_with_an_underscore(
    owner: str, method_name: str | None, expected: str
) -> None:
    assert mcp_name(owner, method_name) == expected


def test_default_name_never_contains_a_dot_or_a_hyphen() -> None:
    name = mcp_name("Knowledge.Bases", "search-all.v2")

    assert re.fullmatch(r"[a-z0-9_]+", name), name


@pytest.mark.parametrize(
    ("explicit", "expected"),
    (
        ("memory.search", "memory_search"),
        ("users.identity", "users_identity"),
        ("report-export", "report_export"),
        ("plain", "plain"),
    ),
)
def test_explicit_name_dots_and_hyphens_become_underscores(explicit: str, expected: str) -> None:
    assert mcp_name("Owner", "method", explicit) == expected


@pytest.mark.parametrize(
    "explicit",
    ("", "Memory.Search", ".memory.search", "memory..search", "memory search", "memory/search"),
)
def test_explicit_name_outside_the_logical_name_rule_is_refused(explicit: str) -> None:
    with pytest.raises(ValueError, match="MCP name"):
        mcp_name("Owner", "method", explicit)


def test_portable_name_has_no_problem() -> None:
    assert mcp_name_problem("trees_create_tree") is None
    assert mcp_name_problem("a" * MCP_NAME_MAX_LENGTH) is None


def test_long_name_problem_names_the_length_and_the_limit() -> None:
    name = "a" * (MCP_NAME_MAX_LENGTH + 1)

    problem = mcp_name_problem(name)

    assert problem is not None
    assert f"{MCP_NAME_MAX_LENGTH + 1} characters" in problem
    assert str(MCP_NAME_MAX_LENGTH) in problem


def test_name_that_starts_with_a_digit_has_a_problem() -> None:
    problem = mcp_name_problem("3d_print")

    assert problem is not None
    assert "letter" in problem


def test_server_key_problems() -> None:
    assert mcp_server_key_problem("workbench-workbench") is None
    assert mcp_server_key_problem("k" * MCP_SERVER_KEY_MAX_LENGTH) is None
    too_long = mcp_server_key_problem("k" * (MCP_SERVER_KEY_MAX_LENGTH + 1))
    assert too_long is not None and str(MCP_SERVER_KEY_MAX_LENGTH) in too_long
    dotted = mcp_server_key_problem("shop.support")
    assert dotted is not None and "dot" in dotted


def test_limits_fit_the_strictest_client_prefix() -> None:
    """Claude Code and Codex publish mcp__<key>__<tool>; the full name has at most 64 characters."""

    key = "k" * MCP_SERVER_KEY_MAX_LENGTH
    tool = "t" * MCP_NAME_MAX_LENGTH

    assert _CLIENT_TOOL_NAME.fullmatch(f"mcp__{key}__{tool}")
    assert _CLIENT_TOOL_NAME.fullmatch(f"mcp_{key}_{tool}")  # Antigravity
    assert len(key) + len(tool) <= 60  # Cursor: server name plus tool name
