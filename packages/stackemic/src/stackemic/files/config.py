"""Settings of the application file locations."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import Mapping

from stackemic.mesh.errors import NetworkConfigError
from stackemic.mesh.scope import validate_data_scope

from .errors import FilesConfigError

APP_LOCATIONS = ("data", "roaming", "config", "state", "cache", "logs", "runtime", "temp")
SITE_LOCATIONS = ("site_data", "site_config", "site_cache")
USER_LOCATIONS = ("documents", "downloads", "desktop", "pictures", "videos", "music")
LOCATIONS = (*APP_LOCATIONS, "project", *SITE_LOCATIONS, *USER_LOCATIONS)
SHAREABLE_LOCATIONS = ("data", "roaming", "config")
FILES_ROOT_ENV = "STACKEMIC_FILES_ROOT"


@dataclass(frozen=True)
class Files:
    """Where the files of one application live, and which files nodes share.

    ``network`` maps ``"<location>"`` or ``"<location>/<folder>"`` to ``"local"`` or
    ``"multi_writer"``; the longest matching folder wins.
    """

    root: str | os.PathLike[str] | None = None
    locations: Mapping[str, str | os.PathLike[str]] = field(default_factory=dict)
    network: Mapping[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.root is not None and not Path(self.root).is_absolute():
            raise FilesConfigError("files.root must be an absolute path")
        locations: dict[str, Path] = {}
        for name, value in dict(self.locations).items():
            if name not in APP_LOCATIONS:
                raise FilesConfigError(
                    f"files.locations may set only {', '.join(APP_LOCATIONS)}: {name!r}"
                )
            if not Path(value).is_absolute():
                raise FilesConfigError(f"files.locations[{name!r}] must be an absolute path")
            locations[name] = Path(value)
        object.__setattr__(self, "locations", MappingProxyType(locations))
        scopes: dict[str, str] = {}
        for key, value in dict(self.network).items():
            _check_scope_key(key)
            try:
                scopes[key] = validate_data_scope(
                    value, what=f"files.network[{key!r}]", allow_owner=False
                )
            except NetworkConfigError as error:
                raise FilesConfigError(str(error)) from None
        object.__setattr__(self, "network", MappingProxyType(scopes))


def _check_scope_key(key: object) -> None:
    if not isinstance(key, str):
        raise FilesConfigError(f"files.network keys must be strings: {key!r}")
    location, _, folder = key.partition("/")
    if location not in SHAREABLE_LOCATIONS:
        raise FilesConfigError(
            f"files.network keys must start with {', '.join(SHAREABLE_LOCATIONS)}: {key!r}"
        )
    if "/" in key and (not folder or any(part in ("", ".", "..") for part in folder.split("/"))):
        raise FilesConfigError(f"files.network folder is invalid: {key!r}")
