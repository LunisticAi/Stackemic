"""Contracts for composed Stackemic applications."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, Literal

ApplicationMode = Literal["merge", "preserve"]


@dataclass(frozen=True)
class ApplicationHandle:
    """Stable handle exposed for one composed application."""

    name: str
    mode: ApplicationMode
    source: Any
    runtime: Any
    mount_path: str | None

    @property
    def project_key(self) -> str:
        project_ref = getattr(self.runtime, "runtime_project_ref", None)
        return str(getattr(project_ref, "key", "") or getattr(self.runtime, "project_key", ""))

    @property
    def source_project_key(self) -> str:
        project_ref = getattr(self.source, "runtime_project_ref", None)
        return str(getattr(project_ref, "key", "") or getattr(self.source, "project_key", ""))

    @property
    def database_url(self) -> str:
        return str(getattr(self.runtime, "database_url", "") or "")

    def stack(self, stack_cls: type[Any], *, principal: Any = None) -> Any:
        """Return an in-process stack interface of this application.

        ``principal`` is the identity its calls carry through auth policies; the caller's
        identity never carries over implicitly. Without one, a route that requires identity
        refuses the call.
        """
        return self.runtime.stack(stack_cls, principal=principal)

    def astack(self, stack_cls: type[Any], *, principal: Any = None) -> Any:
        """Return an async in-process stack interface of this application.

        ``principal`` is the identity its calls carry through auth policies; the caller's
        identity never carries over implicitly. Without one, a route that requires identity
        refuses the call.
        """
        return self.runtime.astack(stack_cls, principal=principal)


class ApplicationRegistry(Mapping[str, ApplicationHandle]):
    """Read-only application handles with attribute access by application name."""

    def __init__(self, applications: Mapping[str, ApplicationHandle] | None = None) -> None:
        self._applications = MappingProxyType(dict(applications or {}))

    def __getitem__(self, name: str) -> ApplicationHandle:
        return self._applications[name]

    def __iter__(self) -> Iterator[str]:
        return iter(self._applications)

    def __len__(self) -> int:
        return len(self._applications)

    def __getattr__(self, name: str) -> ApplicationHandle:
        if name.startswith("_"):
            raise AttributeError(name)
        try:
            return self._applications[name]
        except KeyError as exc:
            raise AttributeError(f"No composed application named {name!r}.") from exc


def application_label(name: str | None) -> str:
    """How an error message names the root application or one composed child."""
    return f"application '{name}'" if name else "the root application"


def shared_name_remedy(*applications: str | None) -> str:
    """What to change when the classes of these applications use one public name."""
    child = next((name for name in reversed(applications) if name), None)
    if child is None or len(set(applications)) == 1:
        return "Rename one class or method."
    return (
        "Rename one class or method, or give the public names of a merged application a prefix: "
        f'Stackemic(..., apps_prefixes={{"{child}": "Prefix"}}).'
    )


def shared_class_name_hint(first: Any, second: Any) -> str:
    """Explain two routes whose owner classes have one name in two applications, or nothing."""
    names = tuple(getattr(route, "application_id", None) for route in (first, second))
    if names[0] == names[1] or getattr(first, "owner", None) != getattr(second, "owner", None):
        return ""
    return (
        f" The first belongs to {application_label(names[0])} and the second to "
        f"{application_label(names[1])}. {shared_name_remedy(*names)}"
    )


__all__ = [
    "ApplicationHandle",
    "ApplicationMode",
    "ApplicationRegistry",
    "application_label",
    "shared_class_name_hint",
    "shared_name_remedy",
]
