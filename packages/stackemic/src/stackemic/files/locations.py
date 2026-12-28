"""Resolve the absolute folder of each preset file location."""

from __future__ import annotations

import os
import tempfile
from pathlib import Path
from types import MappingProxyType
from typing import Mapping

from platformdirs import (
    PlatformDirs,
    user_desktop_path,
    user_documents_path,
    user_downloads_path,
    user_music_path,
    user_pictures_path,
    user_videos_path,
)

from .config import (
    APP_LOCATIONS,
    FILES_ROOT_ENV,
    SITE_LOCATIONS,
    Files,
)
from .errors import FilesConfigError


def _platform_path(name: str, project_key: str) -> Path:
    dirs = PlatformDirs(appname=project_key, appauthor=False)
    if name == "data":
        return Path(dirs.user_data_path) / "data"
    if name == "roaming":
        roaming = PlatformDirs(appname=project_key, appauthor=False, roaming=True)
        return Path(roaming.user_data_path) / "roaming"
    if name == "config":
        return Path(dirs.user_config_path) / "config"
    if name == "state":
        return Path(dirs.user_state_path) / "state"
    if name == "cache":
        return Path(dirs.user_cache_path) / "cache"
    if name == "logs":
        return Path(dirs.user_log_path) / "logs"
    if name == "runtime":
        return Path(dirs.user_runtime_path) / "runtime"
    return Path(tempfile.gettempdir()) / project_key / "temp"


def resolve_locations(
    config: Files,
    *,
    project_key: str,
    mode: str,
    project_root: Path,
) -> Mapping[str, Path]:
    """Map every location name to an absolute path. Creates no folder."""
    env_value = os.environ.get(FILES_ROOT_ENV)
    env_root: Path | None = None
    if env_value:
        env_root = Path(env_value)
        if not env_root.is_absolute():
            raise FilesConfigError(f"{FILES_ROOT_ENV} must be an absolute path")

    resolved: dict[str, Path] = {}
    for name in APP_LOCATIONS:
        if name in config.locations:
            resolved[name] = Path(config.locations[name])
        elif config.root is not None:
            resolved[name] = Path(config.root) / name
        elif env_root is not None:
            resolved[name] = env_root / name
        elif mode == "dev":
            resolved[name] = Path(project_root) / ".stackemic" / "files" / name
        else:
            resolved[name] = _platform_path(name, project_key)

    resolved["project"] = Path(project_root)

    site = PlatformDirs(appname=project_key, appauthor=False)
    site_paths = {
        "site_data": site.site_data_path,
        "site_config": site.site_config_path,
        "site_cache": site.site_cache_path,
    }
    for name in SITE_LOCATIONS:
        resolved[name] = Path(site_paths[name])

    resolved["documents"] = Path(user_documents_path())
    resolved["downloads"] = Path(user_downloads_path())
    resolved["desktop"] = Path(user_desktop_path())
    resolved["pictures"] = Path(user_pictures_path())
    resolved["videos"] = Path(user_videos_path())
    resolved["music"] = Path(user_music_path())
    return MappingProxyType(resolved)
