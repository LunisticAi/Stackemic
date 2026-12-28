"""Application files: preset locations and relative paths."""

from __future__ import annotations

from .api import FileInfo, FilesAPI
from .config import (
    APP_LOCATIONS,
    FILES_ROOT_ENV,
    LOCATIONS,
    SHAREABLE_LOCATIONS,
    SITE_LOCATIONS,
    USER_LOCATIONS,
    Files,
)
from .errors import (
    FileLocationError,
    FileLocationReadOnly,
    FilePathError,
    FilesConfigError,
    FilesTransactionError,
)

__all__ = [
    "APP_LOCATIONS",
    "FILES_ROOT_ENV",
    "FileInfo",
    "FileLocationError",
    "FileLocationReadOnly",
    "FilePathError",
    "Files",
    "FilesAPI",
    "FilesConfigError",
    "FilesTransactionError",
    "LOCATIONS",
    "SHAREABLE_LOCATIONS",
    "SITE_LOCATIONS",
    "USER_LOCATIONS",
]
