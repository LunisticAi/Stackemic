"""File download results for Stackemic endpoints.

An endpoint that declares ``-> DownloadFile`` returns a binary body instead of
JSON. ``RouteSpec.returns_file`` derives that fact from the return annotation,
and every transport surface reads it from there.
"""

from __future__ import annotations

import mimetypes
import os
import re
import stat
from dataclasses import dataclass
from typing import Any, Optional, Union

_MAX_FILENAME_LENGTH = 255
_DEFAULT_MEDIA_TYPE = "application/octet-stream"
_MEDIA_TYPE_PATTERN = re.compile(
    r"^[A-Za-z0-9][A-Za-z0-9!#$&^_.+-]*/[A-Za-z0-9][A-Za-z0-9!#$&^_.+-]*"
    r"(?:;[ ]?[A-Za-z0-9!#$&^_.+-]+=[A-Za-z0-9!#$&^_.+-]+)*$"
)

PathSource = Union[str, "os.PathLike[str]"]


@dataclass(frozen=True)
class DownloadFile:
    """A file that an endpoint returns as the response body.

    Build it with :meth:`from_path` or :meth:`from_bytes`. Exactly one of
    ``path`` and ``content`` is set.

    Attributes:
        filename: Name the client saves the file as. It must not contain path
            separators or control characters.
        media_type: Value of the ``Content-Type`` header.
        inline: ``True`` sends ``Content-Disposition: inline``; the default
            ``False`` sends ``attachment``.
        path: Absolute path of a regular file on the server.
        content: In-memory file body.
    """

    filename: str
    media_type: str
    inline: bool = False
    path: Optional[str] = None
    content: Optional[bytes] = None

    def __post_init__(self) -> None:
        if (self.path is None) == (self.content is None):
            raise ValueError("DownloadFile requires exactly one of path or content.")
        if self.content is not None and not isinstance(self.content, bytes):
            raise TypeError("DownloadFile content must be bytes.")
        if self.path is not None and not os.path.isabs(self.path):
            raise ValueError("DownloadFile path must be an absolute path.")
        _validate_filename(self.filename)
        _validate_media_type(self.media_type)

    @classmethod
    def from_path(
        cls,
        path: PathSource,
        *,
        filename: Optional[str] = None,
        media_type: Optional[str] = None,
        inline: bool = False,
    ) -> "DownloadFile":
        """Send the regular file at ``path``.

        ``filename`` defaults to the base name of ``path``. ``media_type``
        defaults to the type guessed from ``filename``.
        """
        resolved_path = os.fspath(path)
        if not isinstance(resolved_path, str):
            raise TypeError("DownloadFile path must be a text path.")
        name = filename if filename is not None else os.path.basename(resolved_path)
        return cls(
            filename=name,
            media_type=media_type if media_type is not None else _guess_media_type(name),
            inline=inline,
            path=resolved_path,
        )

    @classmethod
    def from_bytes(
        cls,
        content: bytes,
        *,
        filename: str,
        media_type: Optional[str] = None,
        inline: bool = False,
    ) -> "DownloadFile":
        """Send ``content`` from memory.

        ``media_type`` defaults to the type guessed from ``filename``.
        """
        return cls(
            filename=filename,
            media_type=media_type if media_type is not None else _guess_media_type(filename),
            inline=inline,
            content=content,
        )

    def resolve_size(self) -> int:
        """Return the body size in bytes.

        A path source must name an existing regular file. A missing file, a
        directory, or a symbolic link raises ``FileNotFoundError``.
        """
        if self.content is not None:
            return len(self.content)
        assert self.path is not None
        try:
            metadata = os.lstat(self.path)
        except FileNotFoundError:
            raise FileNotFoundError(self.path) from None
        if not stat.S_ISREG(metadata.st_mode):
            raise FileNotFoundError(self.path)
        return int(metadata.st_size)


def is_download_file_annotation(annotation: Any) -> bool:
    """Return whether a return annotation declares a file download route."""
    return annotation is DownloadFile


def _guess_media_type(filename: str) -> str:
    guessed, _ = mimetypes.guess_type(filename, strict=False)
    return guessed or _DEFAULT_MEDIA_TYPE


def _validate_filename(filename: str) -> None:
    if not isinstance(filename, str) or not filename:
        raise ValueError("DownloadFile filename must be a non-empty string.")
    if len(filename) > _MAX_FILENAME_LENGTH:
        raise ValueError(
            f"DownloadFile filename must be at most {_MAX_FILENAME_LENGTH} characters."
        )
    if filename in {".", ".."} or "/" in filename or "\\" in filename:
        raise ValueError("DownloadFile filename must not contain path separators.")
    if any(ord(character) < 0x20 or ord(character) == 0x7F for character in filename):
        raise ValueError("DownloadFile filename must not contain control characters.")


def _validate_media_type(media_type: str) -> None:
    if not isinstance(media_type, str) or not _MEDIA_TYPE_PATTERN.fullmatch(media_type):
        raise ValueError(f"DownloadFile media_type is not a valid media type: {media_type!r}")


__all__ = ["DownloadFile", "is_download_file_annotation"]
