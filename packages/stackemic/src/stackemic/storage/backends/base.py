"""Storage backend protocol and base types.

Defines the interface that all storage backends must implement.

Implementations must consume `data` via `read` in bounded chunks and never
assume a single whole-buffer `read()`.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import BinaryIO, Optional, Protocol, runtime_checkable


@dataclass
class StoredFile:
    """Metadata about a stored file.

    Returned by storage backend save operations.

    Attributes:
        key: Unique identifier/path for the file.
        size: File size in bytes.
        content_type: MIME type of the file.
        url: Public URL to access the file (if available).
        etag: Entity tag for caching (if available).
        metadata: Additional backend-specific metadata.
    """

    key: str
    size: int
    content_type: str
    url: Optional[str] = None
    etag: Optional[str] = None
    metadata: dict = None  # type: ignore

    def __post_init__(self) -> None:
        if self.metadata is None:
            self.metadata = {}


@runtime_checkable
class StorageBackend(Protocol):
    """Protocol for storage backends.

    Implement this interface to create custom storage backends
    (e.g., Azure Blob Storage, Google Cloud Storage, etc.)

    All methods are async for consistency, even if the underlying
    implementation is synchronous.

    Example:
        class AzureBlobStorage:
            async def save(self, key, data, content_type):
                # Upload to Azure Blob Storage
                ...

            async def get(self, key):
                # Download from Azure
                ...
    """

    async def save(
        self,
        key: str,
        data: BinaryIO,
        content_type: str = "application/octet-stream",
    ) -> StoredFile:
        """Save a file to storage.

        Args:
            key: Unique key/path for the file (e.g., "images/photo.jpg").
            data: File-like object with content to save. Must be read in chunks.
            content_type: MIME type of the file.

        Returns:
            StoredFile with metadata about the saved file.

        Example:
            stored = await storage.save(
                "uploads/2024/01/image.jpg",
                file.file,
                file.content_type,
            )
            print(f"Saved to: {stored.url}")
        """
        ...

    async def get(self, key: str) -> Optional[bytes]:
        """Get file content by key.

        Args:
            key: The file's unique key.

        Returns:
            File content as bytes, or None if not found.

        Example:
            content = await storage.get("uploads/image.jpg")
            if content:
                return Response(content, media_type="image/jpeg")
        """
        ...

    async def delete(self, key: str) -> bool:
        """Delete a file by key.

        Args:
            key: The file's unique key.

        Returns:
            True if file was deleted, False if not found.

        Example:
            deleted = await storage.delete("uploads/old-image.jpg")
            if deleted:
                print("File removed")
        """
        ...

    async def exists(self, key: str) -> bool:
        """Check if a file exists.

        Args:
            key: The file's unique key.

        Returns:
            True if file exists.
        """
        ...

    async def get_url(
        self,
        key: str,
        expires: int = 3600,
    ) -> Optional[str]:
        """Get URL to access the file.

        For private storage, this may return a signed/presigned URL.
        For public storage, returns the permanent URL.

        Args:
            key: The file's unique key.
            expires: URL expiration in seconds (for signed URLs).

        Returns:
            URL to access the file, or None if not found.

        Example:
            url = await storage.get_url("uploads/image.jpg", expires=3600)
            return {"download_url": url}
        """
        ...


__all__ = [
    "StorageBackend",
    "StoredFile",
]
