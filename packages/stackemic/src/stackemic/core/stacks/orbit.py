from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping

from ..contracts.class_arguments import object_from_class
from ..contracts.requirements import Requirement

OrbitContext = Mapping[str, Any] | Callable[..., Mapping[str, Any]]

_SLUG_PATTERN = re.compile(r"^[a-z][a-z0-9_-]*$")
_RESERVED_SLUGS = {"orbits"}


@dataclass(frozen=True)
class Orbit:
    """Declarative Stackemic composition imported into one host runtime."""

    slug: str
    stacks: tuple[type[Any], ...] = ()
    factories: tuple[type[Any], ...] = ()
    plugins: tuple[Any, ...] = ()
    disabled_plugins: tuple[Any, ...] = ()
    ctx: OrbitContext | None = None
    requirements: tuple[Requirement, ...] = ()
    metadata: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        slug = str(self.slug or "").strip()
        if not _SLUG_PATTERN.fullmatch(slug) or slug in _RESERVED_SLUGS:
            raise ValueError(
                "Orbit slug must start with a lowercase letter, contain only lowercase "
                "letters, numbers, underscores, or hyphens, and must not be reserved."
            )
        if self.ctx is not None and not isinstance(self.ctx, Mapping) and not callable(self.ctx):
            raise TypeError("Orbit ctx must be a mapping, callable provider, or None.")
        if not isinstance(self.metadata, Mapping):
            raise TypeError("Orbit metadata must be a mapping.")

        requirements = tuple(self.requirements)
        if any(not isinstance(item, Requirement) for item in requirements):
            raise TypeError("Orbit requirements must contain Requirement values.")

        object.__setattr__(self, "slug", slug)
        object.__setattr__(self, "requirements", requirements)
        object.__setattr__(self, "stacks", tuple(self.stacks))
        object.__setattr__(self, "factories", tuple(self.factories))
        for option in ("plugins", "disabled_plugins"):
            values = (object_from_class(item, option=option) for item in getattr(self, option))
            object.__setattr__(self, option, tuple(values))
        object.__setattr__(
            self, "ctx", dict(self.ctx) if isinstance(self.ctx, Mapping) else self.ctx
        )
        object.__setattr__(self, "metadata", dict(self.metadata))


__all__ = ["Orbit", "OrbitContext"]
