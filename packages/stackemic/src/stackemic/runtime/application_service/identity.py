"""Stable identity handshake for one installed application runtime."""

from __future__ import annotations

import hashlib
import json
from enum import Enum
from typing import Any

from packaging.version import InvalidVersion, Version

from stackemic.version import __version__ as stackemic_version

from .app_registry import InstalledAppNotFound, find_app_entry_point
from .artifact import application_artifact_identity, execution_identity
from .paths import canonical_app_name

APPLICATION_RUNTIME_API_VERSION = 4


def application_runtime_fingerprint(app_name: str) -> str:
    """Fingerprint compatible core/app versions without loading the app."""

    payload = application_runtime_identity(app_name)
    return runtime_identity_fingerprint(payload)


def runtime_identity_fingerprint(payload: dict[str, Any]) -> str:
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def application_runtime_identity(app_name: str) -> dict[str, Any]:
    """Describe the installed core/app generation without loading its factory."""

    identity = canonical_app_name(app_name)
    try:
        entry_point = find_app_entry_point(identity)
    except InstalledAppNotFound:
        entry_point = None
    distribution = getattr(entry_point, "dist", None)
    artifact = application_artifact_identity(identity)
    return {
        "api_version": APPLICATION_RUNTIME_API_VERSION,
        "app_name": identity,
        "stackemic_version": str(stackemic_version),
        "entry_point": str(entry_point.value) if entry_point is not None else "",
        "distribution": (_distribution_name(distribution) if distribution is not None else ""),
        "distribution_version": (
            str(getattr(distribution, "version", "") or "") if distribution is not None else ""
        ),
        "artifact_identity": artifact["digest"],
        "installed_migration_identity": artifact["migration_manifest_identity"],
        "execution_identity": execution_identity(),
    }


class RuntimeIdentityRelation(Enum):
    """How a desired runtime identity relates to the identity of a running runtime."""

    SAME = "same"
    NEWER = "newer"
    OLDER = "older"
    # The same installation (interpreter and environment prefix) holds other content or
    # an unordered change, such as new content of an editable install.
    CHANGED = "changed"
    # Another installation of the app, and the versions do not order the two.
    OTHER_INSTALLATION = "other_installation"


_CONTRACT_FIELDS = ("api_version", "app_name", "entry_point", "distribution")
_VERSION_FIELDS = ("stackemic_version", "distribution_version")


def compare_runtime_identities(
    desired: dict[str, Any],
    current: dict[str, Any],
) -> RuntimeIdentityRelation:
    """Compare two identities of one app without permitting a generation downgrade.

    Versions order two identities of one app contract, also across installations.
    Without an order, the same installation changed, or the identities belong to two
    installations of the app.
    """

    order = _version_order(desired, current)
    if order is not None and order > 0:
        return RuntimeIdentityRelation.NEWER
    if order is not None and order < 0:
        return RuntimeIdentityRelation.OLDER
    if installation_prefix(desired) != installation_prefix(current):
        # The environment prefix is the installation; another interpreter in the same
        # prefix, such as a venv recreated with a newer Python, is the same installation.
        return RuntimeIdentityRelation.OTHER_INSTALLATION
    if desired == current:
        return RuntimeIdentityRelation.SAME
    return RuntimeIdentityRelation.CHANGED


def _version_order(desired: dict[str, Any], current: dict[str, Any]) -> int | None:
    """Return 1, -1, or 0 when the versions order the identities, else ``None``."""

    if any(desired.get(field) != current.get(field) for field in _CONTRACT_FIELDS):
        return None
    comparisons: list[int] = []
    for field in _VERSION_FIELDS:
        try:
            desired_version = Version(str(desired.get(field) or ""))
            current_version = Version(str(current.get(field) or ""))
        except InvalidVersion:
            return None
        comparisons.append(
            (desired_version > current_version) - (desired_version < current_version)
        )
    if all(value >= 0 for value in comparisons) and any(value > 0 for value in comparisons):
        return 1
    if all(value <= 0 for value in comparisons) and any(value < 0 for value in comparisons):
        return -1
    if any(value != 0 for value in comparisons):
        return None
    return 0


def installation_prefix(identity: dict[str, Any]) -> str:
    """Return the environment prefix that an identity runs from, or an empty string."""

    execution = identity.get("execution_identity")
    prefix = execution.get("prefix") if isinstance(execution, dict) else None
    return prefix if isinstance(prefix, str) else ""


def _distribution_name(distribution: Any) -> str:
    try:
        value = distribution.metadata["Name"]
    except (KeyError, TypeError):
        value = ""
    return str(value or "")


__all__ = [
    "APPLICATION_RUNTIME_API_VERSION",
    "RuntimeIdentityRelation",
    "application_runtime_fingerprint",
    "application_runtime_identity",
    "compare_runtime_identities",
    "installation_prefix",
    "runtime_identity_fingerprint",
]
