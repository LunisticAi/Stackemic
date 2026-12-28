from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal, Mapping

SchemaManagementMode = Literal["bootstrap", "verify"]
SCHEMA_MANAGEMENT_MODES = frozenset({"bootstrap", "verify"})


@dataclass(frozen=True)
class SchemaManagementConfig:
    """How the application starts against its database: `bootstrap` upgrades it, `verify` reads."""

    mode: SchemaManagementMode = "verify"

    def __post_init__(self) -> None:
        mode = str(self.mode).strip().lower()
        if mode not in SCHEMA_MANAGEMENT_MODES:
            raise ValueError("schema_management.mode must be one of: bootstrap, verify")
        object.__setattr__(self, "mode", mode)


def resolve_schema_management_config(
    schema_management: SchemaManagementConfig | Mapping[str, Any] | None,
    *,
    runtime_mode: str | None = None,
) -> SchemaManagementConfig:
    if schema_management is None:
        config = SchemaManagementConfig(mode="bootstrap" if runtime_mode == "dev" else "verify")
    elif isinstance(schema_management, SchemaManagementConfig):
        config = schema_management
    else:
        if not isinstance(schema_management, Mapping):
            raise TypeError("schema_management must be a mapping or SchemaManagementConfig.")
        unexpected = sorted(set(schema_management) - {"mode"})
        if unexpected:
            raise TypeError("unexpected schema_management option(s): " + ", ".join(unexpected))
        config = SchemaManagementConfig(**dict(schema_management))

    if runtime_mode == "prod" and config.mode == "bootstrap":
        raise ValueError(
            "Development schema bootstrap is forbidden in production; "
            "run `stackemic migrate upgrade` and use mode='verify'."
        )
    return config


__all__ = [
    "SCHEMA_MANAGEMENT_MODES",
    "SchemaManagementConfig",
    "SchemaManagementMode",
    "resolve_schema_management_config",
]
