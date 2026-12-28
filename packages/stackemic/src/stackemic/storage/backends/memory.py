"""In-memory storage backend for testing.

Stores files in memory without persisting to disk.
Perfect for unit tests and development.

Example:
    from stackemic.storage import MemoryStorage, UploadPolicy

    storage = MemoryStorage(policy=UploadPolicy(max_bytes=5 * 1024 * 1024))

    # Use in tests
    def test_upload():
        storage = MemoryStorage(policy=UploadPolicy(max_bytes=5 * 1024 * 1024))

        # Simulate upload
        stored = await storage.save("test.txt", file_data, "text/plain")

        # Verify
        assert "test.txt" in storage.files
        content = await storage.get("test.txt")
        assert content == b"test content"
"""

from __future__ import annotations

import hashlib
from typing import BinaryIO, Dict, Optional, Tuple

from ..policy import UploadPolicy
from .base import StoredFile


class MemoryStorage:
    """In-memory storage backend.

    Stores files in a dictionary for testing purposes.
    All data is lost when the instance is garbage collected.

    Attributes:
        files: Dictionary mapping keys to (content, content_type) tuples.

    Example:
        storage = MemoryStorage(policy=UploadPolicy(max_bytes=5 * 1024 * 1024))

        # Save
        stored = await storage.save("test.jpg", file, "image/jpeg")

        # Check contents
        assert "test.jpg" in storage.files
        content, content_type = storage.files["test.jpg"]

        # Clear between tests
        storage.clear()
    """

    def __init__(
        self,
        policy: UploadPolicy,
        base_url: str = "/memory",
    ) -> None:
        """Initialize memory storage.

        Args:
            base_url: URL prefix for generated URLs.
        """
        self.files: Dict[str, Tuple[bytes, str]] = {}
        self.base_url = base_url.rstrip("/")
        self.policy = policy

    async def save(
        self,
        key: str,
        data: BinaryIO,
        content_type: str = "application/octet-stream",
    ) -> StoredFile:
        """Save file to memory.

        Args:
            key: File key.
            data: File-like object.
            content_type: MIME type.

        Returns:
            StoredFile with metadata.
        """
        if not self.policy.allow_overwrite and key in self.files:
            raise ValueError(f"File already exists and overwrite is disabled: {key}")

        total = 0
        chunk_size = max(int(self.policy.chunk_size), 1)
        max_bytes = int(self.policy.max_bytes)
        digest = hashlib.sha256()
        chunks = []
        while True:
            chunk = data.read(chunk_size)
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                raise ValueError(f"File too large: {total} bytes (max: {max_bytes})")
            digest.update(chunk)
            chunks.append(chunk)

        content = b"".join(chunks)
        self.files[key] = (content, content_type)

        etag = digest.hexdigest()

        return StoredFile(
            key=key,
            size=len(content),
            content_type=content_type,
            url=f"{self.base_url}/{key}",
            etag=etag,
        )

    async def get(self, key: str) -> Optional[bytes]:
        """Get file content from memory.

        Args:
            key: File key.

        Returns:
            File content or None.
        """
        if key in self.files:
            return self.files[key][0]
        return None

    async def delete(self, key: str) -> bool:
        """Delete file from memory.

        Args:
            key: File key.

        Returns:
            True if deleted.
        """
        if key in self.files:
            del self.files[key]
            return True
        return False

    async def exists(self, key: str) -> bool:
        """Check if file exists.

        Args:
            key: File key.

        Returns:
            True if exists.
        """
        return key in self.files

    async def get_url(
        self,
        key: str,
        expires: int = 3600,
    ) -> Optional[str]:
        """Get URL for file.

        Args:
            key: File key.
            expires: Ignored for memory storage.

        Returns:
            URL or None.
        """
        if key in self.files:
            return f"{self.base_url}/{key}"
        return None

    def clear(self) -> None:
        """Clear all stored files.

        Useful for cleaning up between tests.

        Example:
            def teardown_function():
                storage.clear()
        """
        self.files.clear()

    def get_content_type(self, key: str) -> Optional[str]:
        """Get content type for a stored file.

        Args:
            key: File key.

        Returns:
            Content type or None.
        """
        if key in self.files:
            return self.files[key][1]
        return None

    async def list_files(self, prefix: str = "") -> list:
        """List all stored files.

        Args:
            prefix: Filter by key prefix.

        Returns:
            List of keys.
        """
        if prefix:
            return [k for k in self.files.keys() if k.startswith(prefix)]
        return list(self.files.keys())

    def __len__(self) -> int:
        """Return number of stored files."""
        return len(self.files)

    def __contains__(self, key: str) -> bool:
        """Check if key exists."""
        return key in self.files


__all__ = ["MemoryStorage"]
