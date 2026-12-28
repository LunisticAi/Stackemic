"""The access model of an application: atomic permissions and named roles.

A permission is one atomic name. A role is a named set of permissions. A grant names
roles or permissions, and a permission name grants itself::

    from stackemic.access import Access

    access = Access(
        permissions=("items.read", "items.write"),
        roles={"editor": ("items.read", "items.write")},
    )

    api = Stackemic("shop", stacks=[...], access=access)

A route names the permissions that it needs with ``permissions=[...]``.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from collections.abc import Set as AbstractSet
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Protocol

__all__ = [
    "ADMIN",
    "Access",
    "AccessError",
    "Principal",
    "ResolvedGrant",
    "allows",
    "validate_permission_name",
]

ADMIN = "admin"
NAME_PATTERN = re.compile(r"^[a-z][a-z0-9]*(?:[._:-][a-z0-9]+)*$")
MAX_NAME_LENGTH = 64
RESERVED_PREFIX = "stackemic."


class AccessError(ValueError):
    """An invalid access model, an unknown name, or a grant that misses a requirement."""


class Principal(Protocol):
    """A caller of a route. ``is_superuser: bool`` is optional."""

    granted: Iterable[str]


def validate_permission_name(value: object, label: str) -> str:
    """Return ``value`` if it is a valid permission or role name."""
    if (
        not isinstance(value, str)
        or len(value) > MAX_NAME_LENGTH
        or value.startswith(RESERVED_PREFIX)
        or NAME_PATTERN.fullmatch(value) is None
    ):
        raise AccessError(f"{label} contains an invalid name: {value!r}")
    return value


def allows(granted: AbstractSet[str], required: Sequence[str], *, require_all: bool) -> bool:
    """Decide whether the granted permissions meet the required ones."""
    if not required:
        return True
    match = all if require_all else any
    return match(name in granted for name in required)


def _names(values: Iterable[object], label: str) -> tuple[str, ...]:
    if isinstance(values, str):
        raise AccessError(f"{label} must be a collection of names, not a string")
    return tuple(validate_permission_name(value, label) for value in values)


@dataclass(frozen=True)
class ResolvedGrant:
    """A stored grant, read with the access model that the application declares now.

    ``names`` are the names of the grant that the model declares, and ``undeclared`` the others.
    ``permissions`` is what the grant gives. ``withheld`` maps each permission that the grant
    names but does not give to the required permissions that the grant misses.
    """

    names: tuple[str, ...]
    permissions: tuple[str, ...]
    undeclared: tuple[str, ...] = ()
    withheld: Mapping[str, tuple[str, ...]] = field(default_factory=dict)


@dataclass(frozen=True)
class Access:
    """The permissions, roles, and requirements that an application declares.

    ``requires`` says that one permission needs other permissions. ``admin`` is always
    a permission: Stackemic owns it, so an application does not declare it.
    """

    permissions: tuple[str, ...] = ()
    roles: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    requires: Mapping[str, tuple[str, ...]] = field(default_factory=dict)

    def __post_init__(self) -> None:
        permissions = _names(self.permissions, "access.permissions")
        if len(set(permissions)) != len(permissions):
            raise AccessError("access.permissions must not contain duplicates")
        if ADMIN in permissions:
            raise AccessError(f"access.permissions must not declare {ADMIN!r}: it always exists")
        object.__setattr__(self, "permissions", permissions)

        roles: dict[str, tuple[str, ...]] = {}
        for name, values in self.roles.items():
            validate_permission_name(name, "access.roles")
            if name == ADMIN or name in permissions:
                raise AccessError(f"access.roles[{name!r}] is already a permission")
            members = self._declared(values, f"access.roles[{name!r}]")
            if not members:
                raise AccessError(f"access.roles[{name!r}] must name at least one permission")
            roles[name] = members
        object.__setattr__(self, "roles", MappingProxyType(roles))

        requires: dict[str, tuple[str, ...]] = {}
        for name, values in self.requires.items():
            self._declared((name,), "access.requires")
            needed = self._declared(values, f"access.requires[{name!r}]")
            if name in needed:
                raise AccessError(f"access.requires[{name!r}] must not require itself")
            requires[name] = needed
        object.__setattr__(self, "requires", MappingProxyType(requires))

    def _declared(self, values: Iterable[object], label: str) -> tuple[str, ...]:
        names = _names(values, label)
        unknown = sorted(set(names) - self.vocabulary)
        if unknown:
            raise AccessError(f"{label} names undeclared permissions: {', '.join(unknown)}")
        return tuple(sorted(set(names)))

    @property
    def vocabulary(self) -> frozenset[str]:
        """Every permission name, with ``admin``."""
        return frozenset((ADMIN, *self.permissions))

    @property
    def names(self) -> frozenset[str]:
        """Every name that a grant can use."""
        return self.vocabulary | frozenset(self.roles)

    def expand(self, names: Iterable[str], *, label: str = "roles") -> tuple[str, ...]:
        """The sorted permissions of a grant. Refuses unknown names and missing requirements."""
        if isinstance(names, str):
            raise AccessError(f"{label} must be a collection of names, not a string")
        granted = tuple(names)
        if not granted:
            raise AccessError(f"{label} must name at least one role or permission")
        for name in granted:
            if name not in self.names:
                raise AccessError(
                    f"{label} names {name!r}, which this application does not declare. "
                    f"Known names: {', '.join(sorted(self.names))}"
                )
        result = self.expand_known(granted)
        for permission in sorted(result):
            missing = sorted(set(self.requires.get(permission, ())) - result)
            if missing:
                raise AccessError(f"{label}: permission {permission!r} needs {', '.join(missing)}")
        return tuple(sorted(result))

    def expand_known(self, names: Iterable[str]) -> frozenset[str]:
        """The permissions of the names that this application declares. Others grant nothing."""
        result: set[str] = set()
        for name in names:
            if name in self.roles:
                result.update(self.roles[name])
            elif name in self.vocabulary:
                result.add(name)
        return frozenset(result)

    def resolve(self, names: Iterable[str]) -> ResolvedGrant:
        """Read a grant that was stored earlier, when the model could declare other names.

        A name that the model does not declare gives nothing, and a permission whose requirement
        the grant does not meet is withheld. ``expand`` is the strict form for names that a
        person types.
        """
        granted = sorted(set(names))
        known = tuple(name for name in granted if name in self.names)
        permissions = set(self.expand_known(known))
        withheld: dict[str, tuple[str, ...]] = {}
        while True:
            missing = {
                name: tuple(sorted(set(self.requires.get(name, ())) - permissions))
                for name in permissions
            }
            unmet = {name: needed for name, needed in missing.items() if needed}
            if not unmet:
                break
            withheld.update(unmet)
            permissions -= unmet.keys()
        return ResolvedGrant(
            names=known,
            permissions=tuple(sorted(permissions)),
            undeclared=tuple(name for name in granted if name not in self.names),
            withheld=dict(sorted(withheld.items())),
        )

    def permissions_of(self, principal: object) -> frozenset[str]:
        """The permissions of ``principal.granted``."""
        granted = getattr(principal, "granted", ())
        return self.expand_known((granted,) if isinstance(granted, str) else granted)

    def merged_with(self, other: Access, *, owner: str) -> Access:
        """Add the model of the merged application ``owner`` to this one."""
        roles = dict(self.roles)
        for name, values in other.roles.items():
            if roles.setdefault(name, values) != values:
                raise AccessError(
                    f"Application {owner!r} declares role {name!r} with other permissions "
                    "than this application"
                )
        requires = dict(self.requires)
        for name, values in other.requires.items():
            requires[name] = tuple(sorted({*requires.get(name, ()), *values}))
        return Access(
            permissions=tuple(dict.fromkeys((*self.permissions, *other.permissions))),
            roles=roles,
            requires=requires,
        )
