"""The lease policy: the certificate permissions that a node needs to hold a lease name."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import AbstractSet, Mapping

from stackemic.mesh.lease_errors import LeaseRefused

__all__ = ["LeasePolicy"]


@dataclass(frozen=True)
class LeasePolicy:
    """Permissions by exact lease name and by name prefix. One of them is enough.

    An exact name wins over a prefix, and the longest matching prefix wins over a shorter one.
    A name that matches neither needs no permission.
    """

    names: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    prefixes: Mapping[str, tuple[str, ...]] = field(default_factory=dict)

    def required(self, name: str) -> tuple[str, ...]:
        if name in self.names:
            return self.names[name]
        matches = [prefix for prefix in self.prefixes if name.startswith(prefix)]
        return self.prefixes[max(matches, key=len)] if matches else ()

    def allows(self, name: str, permissions: AbstractSet[str]) -> bool:
        required = self.required(name)
        return not required or any(permission in permissions for permission in required)

    def check(self, name: str, permissions: AbstractSet[str]) -> None:
        if not self.allows(name, permissions):
            raise LeaseRefused(
                f"lease {name!r} needs the permission {' or '.join(self.required(name))}"
            )
