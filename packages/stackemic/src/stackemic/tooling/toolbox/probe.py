"""Verify the installed wheel and native export without starting its lifespan."""

from __future__ import annotations

import hashlib
import json
import posixpath
import sys
from importlib import metadata
from pathlib import Path
from typing import Any

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name
from packaging.version import Version

from stackemic.adapters.sdk import adapter_application_for_target
from stackemic.runtime.application_service.app_registry import (
    find_app_entry_point,
    load_adapter_applications,
    resolve_app,
)
from stackemic.runtime.application_service.file_exports import (
    load_adapter_application_export,
    parse_adapter_export_name,
)

from .probe_protocol import (
    PROBE_ERROR_PREFIX,
    PROBE_FIELDS,
    PROBE_PROTOCOL,
    PROBE_PROTOCOL_DIFFERS,
    PROBE_PROTOCOL_EXIT,
)


class ProbeError(LookupError):
    """A controlled, credential-free reason safe to report to the parent."""


def _installed_payload(distribution: Any, expected: dict[str, str]) -> None:
    if not expected:
        raise ProbeError("private payload missing")
    # The payload is the private payload folder (flat layout) or the application package
    # (src layout): the common folder of the expected files.
    prefix = posixpath.commonpath([posixpath.dirname(name) for name in expected]) + "/"
    files = {str(file) for file in distribution.files or () if str(file).startswith(prefix)}
    if files != set(expected):
        raise ProbeError("private payload file list differs from built wheel")
    root = Path(distribution.locate_file(""))
    payload_dir = root / prefix
    actual = {
        path.relative_to(root).as_posix()
        for path in payload_dir.rglob("*")
        if path.is_file() and "__pycache__" not in path.relative_to(payload_dir).parts
    }
    if actual != set(expected):
        raise ProbeError("private payload has missing or undeclared files")
    for name, digest in expected.items():
        path = Path(distribution.locate_file(name))
        if not path.is_relative_to(root) or not path.is_file() or path.is_symlink():
            raise ProbeError("private payload file missing or unsafe")
        if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
            raise ProbeError("private payload hash differs from built wheel")


def probe(
    application: str,
    interface: str,
    surface: str,
    export_names: tuple[str, ...],
    executable: str,
    distribution_name: str,
    version: str,
    script_target: str,
    payload_hashes: dict[str, str],
    scripts: dict[str, str],
    requirements: tuple[str, ...],
    extras: tuple[str, ...] = (),
) -> None:
    entry = find_app_entry_point(application)
    distribution = entry.dist
    if (
        distribution is None
        or canonicalize_name(distribution.metadata["Name"]) != distribution_name
    ):
        raise ProbeError("distribution differs from built wheel")
    if distribution.version != version:
        raise ProbeError("distribution version differs from built wheel")
    _installed_payload(distribution, payload_hashes)
    matching_scripts = [
        item
        for item in distribution.entry_points
        if item.group == "console_scripts" and item.name == executable
    ]
    if len(matching_scripts) != 1 or matching_scripts[0].value != script_target:
        raise ProbeError("executable target differs from built wheel")
    installed_scripts = {
        item.name: item.value
        for item in distribution.entry_points
        if item.group == "console_scripts"
    }
    if installed_scripts != scripts:
        raise ProbeError("console scripts differ from built wheel")
    if set(distribution.requires or ()) != set(requirements):
        raise ProbeError("installed dependency missing or incompatible")
    for raw in requirements:
        requirement = Requirement(raw)
        if requirement.marker is not None and not any(
            requirement.marker.evaluate({"extra": extra}) for extra in ("", *extras)
        ):
            continue
        try:
            installed_version = metadata.version(requirement.name)
        except metadata.PackageNotFoundError as exc:
            raise ProbeError("installed dependency missing or incompatible") from exc
        if requirement.specifier and Version(installed_version) not in requirement.specifier:
            raise ProbeError("installed dependency missing or incompatible")

    owner = resolve_app(application)
    published = load_adapter_applications(application, owner)
    if interface == "app":
        declared = set()
        for entry_point in distribution.entry_points:
            if entry_point.group == "stackemic.adapter-applications":
                export_owner, export_interface, attribute = parse_adapter_export_name(
                    entry_point.name
                )
                if export_owner != application:
                    raise ProbeError("adapter export has wrong owner or target")
                declared.add(f"{export_interface}.{attribute or export_interface}")
        if declared != set(export_names) or len(published) != len(export_names):
            raise ProbeError("adapter export has wrong owner or target")
        return
    candidates = []
    selected_exports = set(export_names)
    for export in distribution.entry_points:
        if export.group != "stackemic.adapter-applications":
            continue
        export_owner, export_interface, attribute = parse_adapter_export_name(export.name)
        if export_owner != application or export_interface != interface:
            continue
        if (attribute or interface) not in selected_exports:
            continue
        target = load_adapter_application_export(export, owner)
        native = adapter_application_for_target(owner, target)
        if (
            native is None
            or not any(item is native for item in published)
            or native.owner is not owner
            or native.target is not target
            or native.interface_name != interface
            or native.application_name != application
            or not native.adapter_name
        ):
            raise ProbeError("adapter export has wrong owner or target")
        if not surface or native.surface_name == surface:
            candidates.append(native)
    if len(candidates) != 1:
        raise ProbeError("no unique registered requested surface")


def _request(arguments: list[str], stdin: str) -> dict[str, Any] | None:
    if arguments:
        return None
    try:
        request = json.loads(stdin)
    except ValueError:
        return None
    if (
        not isinstance(request, dict)
        or type(request.get("protocol")) is not int
        or request["protocol"] != PROBE_PROTOCOL
        or set(request) != PROBE_FIELDS | {"protocol"}
    ):
        return None
    del request["protocol"]
    return request


def main(argv: list[str] | None = None, *, stdin: str | None = None) -> int:
    arguments = sys.argv[1:] if argv is None else argv
    if stdin is None:
        stdin = "" if arguments else sys.stdin.read()
    request = _request(arguments, stdin)
    if request is None:
        print(f"{PROBE_ERROR_PREFIX}{PROBE_PROTOCOL_DIFFERS}", file=sys.stderr)
        return PROBE_PROTOCOL_EXIT
    try:
        for key in ("export_names", "requirements", "extras"):
            request[key] = tuple(request[key])
        probe(**request)
    except (LookupError, ValueError, TypeError, ImportError, OSError, KeyError) as exc:
        reason = str(exc) if isinstance(exc, ProbeError) else type(exc).__name__
        print(f"{PROBE_ERROR_PREFIX}{reason}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
