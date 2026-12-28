"""The versions that a node announces to its peers."""

from __future__ import annotations

from dataclasses import dataclass

from packaging.version import InvalidVersion, Version

from stackemic.mesh.config import ReleaseRelation
from stackemic.version import __version__


@dataclass(frozen=True)
class NodeVersions:
    stackemic: str
    application: str | None


def installed_application_version(application: str) -> str | None:
    """The version of the installed distribution of ``application``, or ``None`` from a checkout."""

    from stackemic.runtime.application_service.app_registry import (
        InstalledAppAmbiguous,
        InstalledAppNotFound,
        find_app_entry_point,
    )

    try:
        entry_point = find_app_entry_point(application)
    except (InstalledAppNotFound, InstalledAppAmbiguous):
        return None
    version = getattr(getattr(entry_point, "dist", None), "version", None)
    return str(version) if version else None


def node_versions(application: str) -> NodeVersions:
    return NodeVersions(str(__version__), installed_application_version(application))


def _parsed(text: str | None) -> Version | None:
    if text is None:
        return None
    try:
        return Version(text)
    except InvalidVersion:
        return None


def release_relation(
    own_version: str | None,
    own_digest: str | None,
    their_version: str | None,
    their_digest: str | None,
) -> ReleaseRelation:
    """How the release of a peer compares with the release of this node.

    Two application versions that differ order the releases (``newer`` or ``older``). Else the
    same replication plan is ``same``, and the same application version with another plan is
    ``collision``: one of the two builds did not change its version. Anything else is
    ``unknown``, for example a node that runs from a checkout and announces no version.
    """

    mine, theirs = _parsed(own_version), _parsed(their_version)
    if mine is not None and theirs is not None and mine != theirs:
        return "newer" if theirs > mine else "older"
    if own_digest is None or their_digest is None:
        return "unknown"
    if own_digest == their_digest:
        return "same"
    if mine is not None and mine == theirs:
        return "collision"
    return "unknown"


__all__ = [
    "NodeVersions",
    "installed_application_version",
    "node_versions",
    "release_relation",
]
