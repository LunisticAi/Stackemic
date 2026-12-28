"""Errors of the application files API."""

from __future__ import annotations


class FilesConfigError(ValueError):
    code = "files_config_invalid"


class FilePathError(ValueError):
    code = "file_path_invalid"


class FileLocationError(LookupError):
    code = "file_location_unknown"


class FileLocationReadOnly(PermissionError):
    code = "file_location_read_only"


class FilesTransactionError(RuntimeError):
    code = "files_transaction_open"
