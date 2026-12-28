"""Stackemic storage primitives.

Provides upload parsing and pluggable storage backends.

Quick Start:
    from stackemic import POST
    from stackemic.storage import UploadFile, UploadPolicy, validate_upload

    policy = UploadPolicy(max_bytes=5 * 1024 * 1024)

    @POST("/upload")
    async def upload(self, file: UploadFile):
        validate_upload(file, policy)
        info = await self.files.write("data", f"uploads/{file.safe_filename}", file.file)
        return {"path": info.path, "size": info.size}
"""

from stackemic.core.contracts.download import DownloadFile

from .backends import (
    MemoryStorage,
    S3Storage,
    StorageBackend,
    StoredFile,
)
from .policy import UploadPolicy
from .upload import UploadFile, validate_upload

__all__ = [
    # Upload
    "UploadFile",
    "validate_upload",
    "UploadPolicy",
    # Download
    "DownloadFile",
    # Backends
    "StorageBackend",
    "StoredFile",
    "S3Storage",
    "MemoryStorage",
]
