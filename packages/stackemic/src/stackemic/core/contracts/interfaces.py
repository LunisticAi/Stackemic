from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Mapping


@dataclass(frozen=True)
class InterfaceDeclaration:
    """One authored projection of a managed endpoint into an interface."""

    interface: str
    kind: str
    target: str = "default"
    name: str | None = None
    options: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        interface = str(self.interface).strip().lower()
        kind = str(self.kind).strip().lower()
        target = str(self.target).strip()
        name = None if self.name is None else str(self.name).strip()
        options = dict(self.options)
        if not interface:
            raise ValueError("InterfaceDeclaration.interface must not be empty.")
        if not kind:
            raise ValueError("InterfaceDeclaration.kind must not be empty.")
        if not target:
            raise ValueError("InterfaceDeclaration.target must not be empty.")
        if self.name is not None and not name:
            raise ValueError("InterfaceDeclaration.name must not be empty when provided.")
        _validate_json_options(options, "InterfaceDeclaration.options")
        object.__setattr__(self, "interface", interface)
        object.__setattr__(self, "kind", kind)
        object.__setattr__(self, "target", target)
        object.__setattr__(self, "name", name)
        object.__setattr__(self, "options", options)

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "target": self.target,
            "name": self.name,
            "options": dict(self.options),
        }


@dataclass(frozen=True)
class InterfaceSurfaceDeclaration:
    """One application-level declaration for a named interface surface."""

    interface: str
    kind: str
    target: str
    options: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        interface = str(self.interface).strip().lower()
        kind = str(self.kind).strip().lower()
        target = str(self.target).strip()
        options = dict(self.options)
        if not interface:
            raise ValueError("InterfaceSurfaceDeclaration.interface must not be empty.")
        if not kind:
            raise ValueError("InterfaceSurfaceDeclaration.kind must not be empty.")
        if not target:
            raise ValueError("InterfaceSurfaceDeclaration.target must not be empty.")
        _validate_json_options(options, "InterfaceSurfaceDeclaration.options")
        object.__setattr__(self, "interface", interface)
        object.__setattr__(self, "kind", kind)
        object.__setattr__(self, "target", target)
        object.__setattr__(self, "options", options)

    def to_dict(self) -> dict[str, Any]:
        return {
            "interface": self.interface,
            "kind": self.kind,
            "target": self.target,
            "options": dict(self.options),
        }


def _validate_json_options(options: Mapping[str, Any], label: str) -> None:
    try:
        json.dumps(options, sort_keys=True)
    except (TypeError, ValueError) as exc:
        raise TypeError(f"{label} must be JSON-serializable.") from exc


def declarations_by_interface(
    declarations: tuple[InterfaceDeclaration, ...] | list[InterfaceDeclaration],
) -> dict[str, tuple[InterfaceDeclaration, ...]]:
    grouped: dict[str, list[InterfaceDeclaration]] = {}
    for declaration in declarations:
        if not isinstance(declaration, InterfaceDeclaration):
            raise TypeError("Endpoint interface metadata contains an invalid declaration.")
        grouped.setdefault(declaration.interface, []).append(declaration)
    return {name: tuple(values) for name, values in grouped.items()}


__all__ = [
    "InterfaceDeclaration",
    "InterfaceSurfaceDeclaration",
    "declarations_by_interface",
]
