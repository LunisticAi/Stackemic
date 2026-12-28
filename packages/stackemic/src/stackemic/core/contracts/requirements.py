"""What a plugin or an Orbit needs from the application that hosts it."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any, Literal, get_args

RequirementKind = Literal["adapter", "runtime_capability", "plugin", "orbit"]


@dataclass(frozen=True, kw_only=True)
class Requirement:
    """One thing that the host application must supply.

    The application does not start when a required one is missing. The error names the
    owner, the missing requirement, and ``reason``.
    """

    kind: RequirementKind
    name: str
    reason: str
    required: bool = True

    def __post_init__(self) -> None:
        if self.kind not in get_args(RequirementKind):
            allowed = ", ".join(get_args(RequirementKind))
            raise ValueError(f"Requirement kind must be one of {allowed}, got {self.kind!r}.")
        if not isinstance(self.name, str) or not self.name.strip():
            raise ValueError("Requirement name must be a non-empty string.")
        object.__setattr__(self, "name", self.name.strip())

    def describe(self) -> dict[str, Any]:
        """Return the requirement as plain data for manifests and tools."""
        return asdict(self)


__all__ = ["Requirement", "RequirementKind"]
