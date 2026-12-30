"""Contracts for composed Stackemic applications."""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, Literal

ApplicationMode = Literal["merge", "preserve"]

_NAME_PREFIX = re.compile(r"[A-Z][A-Za-z0-9]*")
# A segment starts with a letter or a digit, so a path never holds "." or "..", a route
# parameter, or one of the framework paths, which start with "/_stackemic".
_PATH_SEGMENT = re.compile(r"[A-Za-z0-9][A-Za-z0-9._~-]*")
_SERVER_NAME = re.compile(r"[A-Za-z0-9._-]+")


class App:
    """One application that a host composes, with the options that the host gives it.

    ``apps=[App(billing, path="/billing")]`` composes a built ``Stackemic`` application, and
    ``apps=[billing]`` is ``apps=[App(billing)]``. A library subclasses ``App``: its constructor
    builds the application and passes the options of the host to ``super().__init__``.

    Args:
        application: The built ``Stackemic`` application.
        mode: ``"merge"`` runs the application in the runtime and the database of the host.
            ``"preserve"`` mounts it with its own runtime and database.
        path: The URL path of the application, ``/apps/<name>`` by default. The path of a merged
            application goes after the ``prefix`` of the host, and ``"/"`` adds nothing.
        prefix: A name such as ``"Billing"`` before the class names of a merged application in
            schemas, generated clients, and default route, CLI and MCP names.
        mcp: Whether the host serves the MCP servers that a merged application declares. A
            mapping gives a server another name, or ``False`` to leave it out.
    """

    def __init__(
        self,
        application: Any,
        *,
        mode: ApplicationMode = "merge",
        path: str | None = None,
        prefix: str = "",
        mcp: bool | Mapping[str, str | Literal[False]] = True,
    ) -> None:
        if not getattr(application, "_is_stackemic_application", False) or isinstance(
            application, type
        ):
            raise TypeError(
                f"App(...) expects a built Stackemic application, got {_described(application)}."
            )
        label = f"App option of application '{application.name}'"
        if mode not in ("merge", "preserve"):
            raise ValueError(f"{label}: mode must be 'merge' or 'preserve', got {mode!r}.")
        self.application = application
        self.mode: ApplicationMode = mode
        self.path = _checked_path(path, label=label, mode=mode)
        self.prefix = _checked_prefix(prefix, label=label, mode=mode)
        self.mcp = _checked_servers(mcp, label=label, mode=mode)

    def on_attach(self, host: Any) -> None:
        """Run once the host that composes this application is built. Override it to bind the host."""


def _described(value: Any) -> str:
    return f"the class {value.__name__}" if isinstance(value, type) else type(value).__name__


def _checked_path(path: Any, *, label: str, mode: str) -> str | None:
    """The path without a trailing slash; "" for the root path, ``None`` for the default."""

    if path is None:
        return None
    if not isinstance(path, str):
        raise TypeError(f"{label}: path must be a string, got {_described(path)}.")
    if path == "/":
        if mode == "preserve":
            raise ValueError(
                f"{label}: path '/' needs merge mode. A preserved application at the root path "
                "hides the routes of the host."
            )
        return ""
    segments = path.removesuffix("/").split("/")
    if segments[0] or len(segments) < 2 or not all(map(_PATH_SEGMENT.fullmatch, segments[1:])):
        raise ValueError(
            f"{label}: path must start with '/', and each segment must start with a letter or a "
            f"digit and contain only letters, digits, '.', '_', '~' and '-', for example "
            f"'/billing'; got {path!r}."
        )
    return "/".join(segments)


def _checked_prefix(prefix: Any, *, label: str, mode: str) -> str:
    if not isinstance(prefix, str):
        raise TypeError(f"{label}: prefix must be a string, got {_described(prefix)}.")
    if not prefix:
        return ""
    if mode == "preserve":
        raise ValueError(
            f"{label}: prefix needs merge mode. A preserved application keeps its own names."
        )
    if not _NAME_PREFIX.fullmatch(prefix):
        raise ValueError(
            f"{label}: prefix must start with an uppercase letter and contain only letters and "
            f"digits, for example 'Billing'; got {prefix!r}."
        )
    return prefix


def _checked_servers(servers: Any, *, label: str, mode: str) -> bool | Mapping[str, Any]:
    if isinstance(servers, bool):
        if not servers and mode == "preserve":
            raise ValueError(_PRESERVED_SERVERS.format(label=label))
        return servers
    if not isinstance(servers, Mapping):
        raise TypeError(
            f"{label}: mcp must be True, False, or a mapping of server names, "
            f"got {_described(servers)}."
        )
    if mode == "preserve":
        raise ValueError(_PRESERVED_SERVERS.format(label=label))
    for name, target in servers.items():
        for value in (name,) if target is False else (name, target):
            if (
                not isinstance(value, str)
                or value in {".", ".."}
                or not _SERVER_NAME.fullmatch(value)
            ):
                raise ValueError(
                    f"{label}: mcp maps the name of a server to another name or to False, and a "
                    f"name contains only letters, digits, '.', '_' and '-'; got {value!r}."
                )
    renamed = [target for target in servers.values() if target is not False]
    repeated = sorted({target for target in renamed if renamed.count(target) > 1})
    if repeated:
        raise ValueError(f"{label}: mcp gives the name {repeated[0]!r} to two servers.")
    return MappingProxyType(dict(servers))


_PRESERVED_SERVERS = (
    "{label}: mcp needs merge mode. A preserved application serves its own MCP servers below "
    "its path."
)


@dataclass(frozen=True)
class ApplicationHandle:
    """Stable handle exposed for one composed application."""

    name: str
    mode: ApplicationMode
    source: Any
    runtime: Any
    mount_path: str | None
    path: str = ""  # Where the routes of the application start, with the prefix of the host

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
        f"apps=[App(..., prefix=\"Prefix\")] for '{child}'."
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


def shared_route_hint(first: str | None, second: str | None) -> str:
    """Explain one route that two applications declare, or nothing."""
    if first == second:
        return ""
    child = second or first
    return (
        f". The first belongs to {application_label(first)} and the second to "
        f"{application_label(second)}. Give a merged application its own path: "
        f"apps=[App(..., path=\"/{child}\")] for '{child}'."
    )


__all__ = [
    "App",
    "ApplicationHandle",
    "ApplicationMode",
    "ApplicationRegistry",
    "application_label",
    "shared_class_name_hint",
    "shared_name_remedy",
    "shared_route_hint",
]
