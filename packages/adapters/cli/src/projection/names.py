"""CLI command naming helpers."""

from __future__ import annotations

import re
from typing import Any


def shell_token(value: Any) -> str:
    text = re.sub(r"[^0-9A-Za-z]+", "-", str(value or "")).strip("-").lower()
    text = re.sub(r"-+", "-", text)
    return text or "command"


def command_tokens_for_route(
    route_spec: Any,
    existing_paths: set[tuple[str, ...]] | None = None,
) -> tuple[str, ...]:
    del existing_paths
    owner = shell_token(getattr(route_spec, "owner", "route"))
    method = shell_token(getattr(route_spec, "method_name", "command"))
    return (owner, method)


def to_cli_name(name: str) -> str:
    return name.replace("_", "-")


def to_env_var(name: str) -> str:
    return re.sub(r"[^a-zA-Z0-9]", "_", name).upper()


__all__ = [
    "command_tokens_for_route",
    "shell_token",
    "to_cli_name",
    "to_env_var",
]
