"""Internal FastMCP server projection records."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal


@dataclass(frozen=True)
class FastMCPServerSpec:
    """Resolved server metadata used by FastMCP runtime assembly."""

    server: str = "default"
    auth: Literal["inherit", "required", "public"] = "inherit"
    installed_auth: Literal["application-context", "runtime-capability"] = "application-context"
    instructions: str | None = None
    version: str | None = None
    website_url: str | None = None
    icons: tuple[dict[str, Any], ...] = ()
    meta: dict[str, Any] | None = None


__all__ = ["FastMCPServerSpec"]
