"""The network scope of an application item: local, or the network form of the item."""

from __future__ import annotations

from typing import Literal

from .errors import NetworkConfigError

NetworkMode = Literal["local", "network"]
DataScope = Literal["local", "owner", "multi_writer"]
ScopeKind = Literal["table", "vector_index", "plugin_table", "file", "job", "network_task"]
ScopeSource = Literal["call", "override", "declared", "mode", "no_network"]

LOCAL = "local"
DEFAULT_QUEUE = "default"
DATA_SCOPES: frozenset[str] = frozenset({"local", "owner", "multi_writer"})
MODES: frozenset[str] = frozenset({"local", "network"})
NETWORK_TASK_SCOPES: frozenset[str] = frozenset({"local", "network"})

__all__ = [
    "DATA_SCOPES",
    "DEFAULT_QUEUE",
    "LOCAL",
    "MODES",
    "NETWORK_TASK_SCOPES",
    "DataScope",
    "NetworkMode",
    "ScopeKind",
    "ScopeSource",
    "mode_default",
    "resolve",
    "validate_data_scope",
    "validate_mode",
    "validate_network_task_scope",
]


def validate_mode(value: object) -> str:
    if not isinstance(value, str) or value not in MODES:
        raise NetworkConfigError(f"network.scope must be 'local' or 'network': {value!r}")
    return value


def validate_data_scope(value: object, *, what: str, allow_owner: bool) -> str:
    allowed = DATA_SCOPES if allow_owner else DATA_SCOPES - {"owner"}
    if not isinstance(value, str) or value not in allowed:
        names = ", ".join(repr(name) for name in sorted(allowed))
        raise NetworkConfigError(f"{what} network scope must be one of {names}: {value!r}")
    return value


def validate_network_task_scope(value: object) -> str:
    if not isinstance(value, str) or value not in NETWORK_TASK_SCOPES:
        raise NetworkConfigError(f"network task scope must be 'local' or 'network': {value!r}")
    return value


def mode_default(kind: ScopeKind, mode: str) -> str:
    if mode == LOCAL:
        return LOCAL
    if kind == "job":
        return DEFAULT_QUEUE
    return "network" if kind == "network_task" else "multi_writer"


def resolve(
    *, kind: ScopeKind, declared: str | None, override: str | None, mode: str, networked: bool
) -> tuple[str, ScopeSource]:
    if not networked:
        return LOCAL, "no_network"
    if override is not None:
        return override, "override"
    if declared is not None:
        return declared, "declared"
    return mode_default(kind, mode), "mode"
