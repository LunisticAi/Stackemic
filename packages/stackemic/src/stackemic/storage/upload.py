"""File upload handling for Stackemic.

Provides the UploadFile class for handling file uploads in endpoints.
"""

from __future__ import annotations

import mimetypes
import os
from dataclasses import dataclass, field
from types import UnionType
from typing import (
    Annotated,
    Any,
    BinaryIO,
    Iterator,
    Optional,
    Union,
    get_args,
    get_origin,
)

from pydantic_core import core_schema

from .policy import UploadPolicy


@dataclass
class UploadFile:
    """Represents an uploaded file.

    Provides a clean interface for accessing file data,
    with convenience methods for reading and metadata.

    Attributes:
        filename: Original filename from the upload.
        content_type: MIME type of the file.
        file: File-like object with the content.
        size: File size in bytes (if known).
    """

    filename: str
    content_type: str
    file: BinaryIO
    size: Optional[int] = None
    headers: dict = field(default_factory=dict)

    # Internal state
    _content: Optional[bytes] = field(default=None, repr=False)

    @classmethod
    def __get_pydantic_core_schema__(cls, source: Any, handler: Any) -> core_schema.CoreSchema:
        """Accept an upload as it is, so that ``Field(max_length=2)`` can limit a list of them."""

        return core_schema.is_instance_schema(cls)

    @classmethod
    def __get_pydantic_json_schema__(cls, schema: Any, handler: Any) -> dict[str, str]:
        return {"type": "string", "format": "binary"}

    async def read(self, size: int = -1) -> bytes:
        """Read file content.

        Args:
            size: Number of bytes to read. -1 for all (default).

        Returns:
            File content as bytes.
        """
        if size == -1:
            if self._content is None:
                self._content = self.file.read()
            return self._content
        return self.file.read(size)

    def read_sync(self, size: int = -1) -> bytes:
        """Synchronous read for non-async contexts.

        Args:
            size: Number of bytes to read.

        Returns:
            File content as bytes.
        """
        if size == -1:
            if self._content is None:
                self._content = self.file.read()
            return self._content
        return self.file.read(size)

    def iter_chunks(self, chunk_size: int) -> Iterator[bytes]:
        """Yield chunks from the underlying stream."""
        if chunk_size <= 0:
            raise ValueError("chunk_size must be > 0")
        while True:
            chunk = self.file.read(chunk_size)
            if not chunk:
                return
            yield chunk

    async def rewind(self) -> None:
        """Reset the underlying stream to the start."""
        try:
            self.file.seek(0)
            self._content = None
        except Exception as exc:
            raise RuntimeError("Failed to rewind upload file") from exc

    async def close(self) -> None:
        """Close the underlying file."""
        try:
            self.file.close()
        except Exception:
            pass

    @property
    def extension(self) -> str:
        """Get file extension (lowercase, with dot)."""
        _, ext = os.path.splitext(self.filename)
        return ext.lower()

    @property
    def safe_filename(self) -> str:
        """Get a safe version of the filename.

        Removes path separators and dangerous characters.
        """
        # Remove path components
        name = os.path.basename(self.filename)
        # Remove null bytes and other dangerous characters
        name = name.replace("\x00", "").replace("/", "_").replace("\\", "_")
        # Limit length
        if len(name) > 255:
            base, ext = os.path.splitext(name)
            name = base[: 255 - len(ext)] + ext
        return name

    @property
    def is_image(self) -> bool:
        if self.content_type == "image/svg+xml" or self.extension == ".svg":
            return False
        if self.content_type.startswith("image/"):
            return True
        return self.extension in [".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp"]

    @property
    def is_video(self) -> bool:
        if self.content_type.startswith("video/"):
            return True
        return self.extension in [".mp4", ".webm", ".mov", ".avi", ".mkv"]

    @property
    def is_audio(self) -> bool:
        if self.content_type.startswith("audio/"):
            return True
        return self.extension in [".mp3", ".wav", ".ogg", ".flac", ".aac", ".m4a"]

    @classmethod
    def from_bytes(
        cls,
        content: bytes,
        filename: str,
        content_type: Optional[str] = None,
    ) -> "UploadFile":
        """Create UploadFile from bytes."""
        import io

        if content_type is None:
            content_type, _ = mimetypes.guess_type(filename)
            content_type = content_type or "application/octet-stream"

        file_obj = io.BytesIO(content)

        return cls(
            filename=filename,
            content_type=content_type,
            file=file_obj,
            size=len(content),
        )

    @classmethod
    def from_path(
        cls,
        path: str,
        filename: Optional[str] = None,
        content_type: Optional[str] = None,
    ) -> "UploadFile":
        """Create UploadFile from a file path."""
        if filename is None:
            filename = os.path.basename(path)

        if content_type is None:
            content_type, _ = mimetypes.guess_type(path)
            content_type = content_type or "application/octet-stream"

        file_obj = open(path, "rb")
        size = os.path.getsize(path)

        return cls(
            filename=filename,
            content_type=content_type,
            file=file_obj,
            size=size,
        )


def _alternatives(expected_type: Any) -> tuple[Any, ...]:
    """The types that ``Annotated``, a union such as ``UploadFile | None``, or a ``type`` allows."""

    if type(expected_type).__name__ == "TypeAliasType":  # Of typing, or of typing_extensions.
        return _alternatives(expected_type.__value__)
    origin = get_origin(expected_type)
    if origin is Annotated:
        return _alternatives(get_args(expected_type)[0])
    if origin in (Union, UnionType):
        return tuple(item for part in get_args(expected_type) for item in _alternatives(part))
    return (expected_type,)


def accepts_upload_list(expected_type: Any) -> bool:
    """Whether a parameter of this type takes a list of uploaded files."""

    return any(
        get_origin(item) is list and UploadFile in _alternatives(get_args(item)[0])
        for item in _alternatives(expected_type)
    )


def accepts_upload(expected_type: Any) -> bool:
    """Whether a parameter of this type takes an uploaded file or a list of them."""

    return UploadFile in _alternatives(expected_type) or accepts_upload_list(expected_type)


def validate_upload(
    file: UploadFile,
    policy: UploadPolicy,
) -> None:
    """Validate an uploaded file using UploadPolicy."""
    from .content_validation import ContentValidationError, validate_upload_content

    if file.size is not None and file.size > policy.max_bytes:
        raise ValueError(f"File too large: {file.size} bytes (max: {policy.max_bytes})")

    if policy.allowed_types:
        if file.content_type not in policy.allowed_types:
            raise ValueError(
                f"Invalid content type: {file.content_type}. "
                f"Allowed: {', '.join(policy.allowed_types)}"
            )

    if policy.allowed_extensions:
        ext = file.extension
        if ext not in policy.allowed_extensions:
            raise ValueError(
                f"Invalid file extension: {ext}. Allowed: {', '.join(policy.allowed_extensions)}"
            )
    try:
        validate_upload_content(file)
    except ContentValidationError as exc:
        raise ValueError(f"{exc.code}: {exc}") from exc


__all__ = [
    "UploadFile",
    "accepts_upload",
    "accepts_upload_list",
    "validate_upload",
]
