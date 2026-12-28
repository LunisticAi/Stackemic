from __future__ import annotations

import os
from typing import Iterable

_RESET = "\x1b[0m"
_BOLD = "\x1b[1m"
_DIM = "\x1b[2m"
_YELLOW = "\x1b[33m"


def colorized_schema_management_logs_enabled() -> bool:
    if os.environ.get("NO_COLOR") is not None:
        return False

    style = (
        (
            os.environ.get("STACKEMIC_SCHEMA_LOG_STYLE")
            or os.environ.get("STACKEMIC_LOG_STYLE")
            or ""
        )
        .strip()
        .lower()
    )
    return style not in {"plain", "none", "off", "no_color", "no-colors"}


def _paint(value: str, color_code: str, *, enabled: bool) -> str:
    if not enabled:
        return value
    return f"{color_code}{value}{_RESET}"


def render_schema_management_server_log(
    *,
    route: str,
    status: str,
    reason: str,
    project_key: str | None,
    db_url: str | None,
    commands: Iterable[str],
    details: str | None = None,
    color: bool | None = None,
) -> str:
    use_color = colorized_schema_management_logs_enabled() if color is None else color
    command_list = [str(command) for command in commands]

    lines = [
        _paint("STACKEMIC DB MANAGEMENT", f"{_BOLD}{_YELLOW}", enabled=use_color),
        f"route: {route}",
        f"status: {status}",
        f"reason: {reason}",
    ]
    if project_key:
        lines.append(f"project_key: {project_key}")
    if db_url:
        lines.append(f"bind: {db_url}")
    if details:
        lines.append(f"details: {details}")
    if command_list:
        lines.append("commands:")
        for command in command_list:
            lines.append(f"  {_paint('$', _DIM, enabled=use_color)} {command}")
    return "\n".join(lines)


__all__ = [
    "colorized_schema_management_logs_enabled",
    "render_schema_management_server_log",
]
