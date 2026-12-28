"""Discovery for installed Stackemic applications owned by the runtime service."""

from __future__ import annotations

import sys
from importlib import metadata
from pathlib import Path
from typing import Any, Iterator, Sequence

from stackemic.packaging.entry_points import (
    ADAPTER_APPLICATIONS_ENTRY_POINT_GROUP,
    APPLICATIONS_ENTRY_POINT_GROUP,
)
from stackemic.runtime.application_service.file_exports import (
    ADAPTER_APPLICATION_EXPORT_VALUE,
    APPLICATION_EXPORT_NAME,
    APPLICATION_EXPORT_VALUE,
    APPLICATION_MODULE_NAME,
    is_application_export_value,
    load_adapter_application_export,
    load_application_export,
    package_export,
    parse_adapter_export_name,
)


class InstalledAppNotFound(LookupError):
    """Raised when an installed app entry-point name does not exist."""


class InstalledAppAmbiguous(LookupError):
    """Raised when more than one distribution claims an app name."""


def list_apps() -> dict[str, str]:
    grouped: dict[str, list[Any]] = {}
    for ep in _iter_app_entry_points():
        grouped.setdefault(str(ep.name), []).append(ep)
    for name, entry_points in grouped.items():
        _reject_duplicate_app_name(name, entry_points)
    return {
        name: _application_export_display(str(entry_points[0].value))
        for name, entry_points in grouped.items()
    }


def resolve_app(name: str) -> Any:
    ep = find_app_entry_point(name)
    value = str(getattr(ep, "value", "") or "")
    if not is_application_export_value(value):
        raise LookupError(
            f"Installed app '{name}' must declare '{APPLICATION_EXPORT_VALUE}' (flat layout) "
            f"or '<package>.app:api' (src layout) in 'stackemic.apps'; received '{value}'."
        )
    return load_application_export(ep)


def load_installed_application(app_name: str) -> Any:
    """Load and identity-check one installed app with its adapter application exports.

    The runtime service and each of its CLI worker processes call this once, so
    every process assembles the same installed application graph.
    """

    stackemic = resolve_app(app_name)
    configured_name = getattr(stackemic, "name", None)
    if configured_name != app_name:
        received = "no application name" if configured_name is None else repr(configured_name)
        raise ValueError(
            f"Installed app entry-point identity '{app_name}' must exactly match "
            f"Stackemic.name; received {received}."
        )
    load_adapter_applications(app_name, stackemic)
    return stackemic


def load_adapter_applications(app_name: str, owner: Any) -> tuple[Any, ...]:
    """Load explicit adapter-native application exports for one installed app."""

    from stackemic.adapters.sdk import adapter_application_for_target

    expected_owner_name = str(getattr(owner, "name", "") or "").strip()
    if expected_owner_name != app_name:
        raise ValueError(
            f"Adapter application owner must be installed app '{app_name}', got "
            f"'{expected_owner_name or '<unnamed>'}'."
        )
    parsed_entry_points: list[tuple[Any, str]] = []
    for entry_point in _iter_adapter_application_entry_points():
        entry_point_name = str(getattr(entry_point, "name", "") or "")
        try:
            owner_name, interface_name, _export_name = parse_adapter_export_name(entry_point_name)
        except ValueError as exc:
            raise ValueError(
                f"Adapter application entry point '{entry_point_name}' is invalid: {exc}"
            ) from exc
        if owner_name == app_name:
            parsed_entry_points.append((entry_point, interface_name))
    parsed_entry_points.sort(key=lambda item: str(item[0].name))
    grouped: dict[str, list[Any]] = {}
    for entry_point, _interface_name in parsed_entry_points:
        grouped.setdefault(str(entry_point.name), []).append(entry_point)
    duplicates = tuple(name for name, values in grouped.items() if len(values) > 1)
    if duplicates:
        raise InstalledAppAmbiguous(
            f"Installed adapter application names are ambiguous: [{', '.join(sorted(duplicates))}]."
        )
    applications: list[Any] = []
    seen_identities: set[str] = set()
    for entry_point, interface_name in parsed_entry_points:
        entry_point_name = str(entry_point.name)
        value = str(getattr(entry_point, "value", "") or "")
        if value != ADAPTER_APPLICATION_EXPORT_VALUE and package_export(value) is None:
            raise LookupError(
                f"Adapter application '{entry_point_name}' must declare "
                f"'{ADAPTER_APPLICATION_EXPORT_VALUE}' (flat layout) or "
                f"'<package>.<interface>:<export>' (src layout); received '{value}'."
            )
        target = load_adapter_application_export(entry_point, owner)
        application = adapter_application_for_target(owner, target)
        if application is None:
            raise TypeError(
                f"Adapter application export '{entry_point_name}' is not registered to "
                f"installed app '{app_name}'."
            )
        if application.owner is not owner:
            raise TypeError(
                f"Adapter application export '{entry_point_name}' belongs to another app instance."
            )
        if interface_name != application.interface_name:
            raise TypeError(
                f"Adapter application export '{entry_point_name}' declares interface "
                f"'{interface_name}' but belongs to '{application.interface_name}'."
            )
        if application.identity in seen_identities:
            raise ValueError(
                f"Adapter application '{application.identity}' has more than one export."
            )
        seen_identities.add(application.identity)
        applications.append(application)
    owner.adapter_application_exports = tuple(applications)
    return tuple(applications)


def find_app_entry_point(name: str) -> Any:
    matches = [ep for ep in _iter_app_entry_points() if ep.name == name]
    _reject_duplicate_app_name(name, matches)
    if matches:
        return matches[0]
    available = ", ".join(sorted(list_apps()))
    raise InstalledAppNotFound(
        f"Installed app '{name}' not found. Available apps: [{available}]"
        if available
        else f"Installed app '{name}' not found. No stackemic.apps entry points are installed."
    )


def _application_export_display(value: str) -> str:
    """Report the application source export instead of the internal resolver marker."""

    if value == APPLICATION_EXPORT_VALUE:
        return f"{APPLICATION_MODULE_NAME}.py:{APPLICATION_EXPORT_NAME}"
    return value


def _reject_duplicate_app_name(name: str, entry_points: Sequence[Any]) -> None:
    if len(entry_points) < 2:
        return
    distributions = sorted({_entry_point_distribution_name(ep) for ep in entry_points})
    raise InstalledAppAmbiguous(
        f"Installed app name '{name}' is ambiguous: multiple distributions expose it: "
        f"[{', '.join(distributions)}]. Exact app names must be globally unique."
    )


def _entry_point_distribution_name(entry_point: Any) -> str:
    distribution = getattr(entry_point, "dist", None)
    if distribution is None:
        return "<unknown>"
    try:
        name = distribution.metadata["Name"]
    except (KeyError, TypeError):
        name = None
    return str(name or "<unknown>")


def infer_app_name(
    script: str | None = None,
    *,
    suffixes: Sequence[str] = (),
    default: str = "app",
) -> str:
    name = Path(script or sys.argv[0] or "").name
    if name.lower().endswith(".exe"):
        name = name[:-4]
    for suffix in suffixes:
        if suffix and name.endswith(suffix):
            return name[: -len(suffix)] or default
    return name or default


def _iter_adapter_application_entry_points() -> Iterator[Any]:
    yield from _iter_entry_points(ADAPTER_APPLICATIONS_ENTRY_POINT_GROUP)


def _iter_app_entry_points() -> Iterator[Any]:
    yield from _iter_entry_points(APPLICATIONS_ENTRY_POINT_GROUP)


def _iter_entry_points(group: str) -> Iterator[Any]:
    try:
        groups = metadata.entry_points()
    except Exception:
        return

    if hasattr(groups, "select"):
        yield from groups.select(group=group)
    else:
        yield from groups.get(group, ())
