"""Integration tests for storage subsystem through Stackemic HTTP routes.

Covers:
- Upload → download → delete lifecycle via HTTP endpoints
- Storage metadata returned in responses
- Storage errors (not found) handled through HTTP
- UploadFile creation and read within route handlers

Also includes direct MemoryStorage/UploadFile unit-level checks to ensure
the backend API is correct before testing through HTTP.
"""

from __future__ import annotations

import base64
import io

import pytest

pytest.importorskip("stackemic.adapters.starlette")

try:
    from stackemic.tooling.testing.helpers import LifespanTestClient as TestClient

    STARLETTE_AVAILABLE = True
except ImportError:
    STARLETTE_AVAILABLE = False

from stackemic import DELETE, GET, POST, BaseModel, Stack
from stackemic.storage import UploadPolicy
from stackemic.storage.backends.base import StoredFile
from stackemic.storage.backends.memory import MemoryStorage
from stackemic.storage.upload import UploadFile

from ._helpers import make_public_app

# ---------------------------------------------------------------------------
# Shared storage instance (module-level, referenced by route handlers)
# ---------------------------------------------------------------------------

_UPLOAD_POLICY = UploadPolicy(max_bytes=1024 * 1024 * 1024)
_storage = MemoryStorage(base_url="/files", policy=_UPLOAD_POLICY)


# ---------------------------------------------------------------------------
# Models with storage-backed routes
# ---------------------------------------------------------------------------


class StorageItem(Stack(BaseModel)):
    __tablename__ = "storage_items"

    @POST("")
    async def upload(self, key: str, data_b64: str, content_type: str = "application/octet-stream"):
        """Save base64-encoded data to storage."""
        raw = base64.b64decode(data_b64)
        stored = await _storage.save(key, io.BytesIO(raw), content_type)
        return {
            "key": stored.key,
            "size": stored.size,
            "content_type": stored.content_type,
            "url": stored.url,
            "etag": stored.etag,
        }

    @GET("/{key}")
    async def download(self, key: str):
        """Download file content as base64."""
        content = await _storage.get(key)
        if content is None:
            return {"error": "not_found"}
        url = await _storage.get_url(key)
        return {
            "key": key,
            "data_b64": base64.b64encode(content).decode(),
            "url": url,
        }

    @DELETE("/{key}")
    async def remove(self, key: str):
        """Delete a file from storage."""
        deleted = await _storage.delete(key)
        return {"deleted": deleted}

    @GET("/{key}/exists")
    async def exists(self, key: str):
        """Check if a file exists."""
        found = await _storage.exists(key)
        return {"exists": found}


pytestmark = pytest.mark.skipif(not STARLETTE_AVAILABLE, reason="Starlette not installed")


# ---------------------------------------------------------------------------
# Model with UploadFile-typed endpoint (multipart binding)
# ---------------------------------------------------------------------------


class MultipartItem(Stack(BaseModel)):
    __tablename__ = "multipart_items"

    @POST("/upload")
    async def upload_file(self, file: UploadFile, description: str = ""):
        content = await file.read()
        return {
            "filename": file.filename,
            "size": len(content),
            "content_type": file.content_type,
            "description": description,
        }

    @POST("/upload-multiple")
    async def upload_multiple(self, files: list[UploadFile], description: str = ""):
        results = []
        for f in files:
            content = await f.read()
            results.append(
                {
                    "filename": f.filename,
                    "size": len(content),
                    "content_type": f.content_type,
                }
            )
        return {"files": results, "description": description}


# ---------------------------------------------------------------------------
# HTTP integration: upload → download → delete lifecycle
# ---------------------------------------------------------------------------


class TestStorageHTTPLifecycle:
    """Upload, download, delete via Stackemic HTTP routes."""

    def setup_method(self):
        _storage.clear()
        self.app = make_public_app(
            "storage_http",
            stacks=[StorageItem],
            prefix="/api",
        )
        self.client = TestClient(self.app.app, raise_server_exceptions=False)

    def test_upload_returns_metadata(self):
        payload = base64.b64encode(b"hello world").decode()
        r = self.client.post(
            "/api/storage_items",
            json={
                "key": "test.txt",
                "data_b64": payload,
                "content_type": "text/plain",
            },
        )
        assert r.status_code == 201
        body = r.json()
        assert body["key"] == "test.txt"
        assert body["size"] == 11
        assert body["content_type"] == "text/plain"
        assert body["url"] == "/files/test.txt"
        assert body["etag"] is not None

    def test_download_after_upload(self):
        payload = base64.b64encode(b"download me").decode()
        self.client.post(
            "/api/storage_items",
            json={
                "key": "dl.bin",
                "data_b64": payload,
            },
        )

        r = self.client.get("/api/storage_items/dl.bin")
        assert r.status_code == 200
        body = r.json()
        assert base64.b64decode(body["data_b64"]) == b"download me"
        assert body["url"] == "/files/dl.bin"

    def test_download_nonexistent_returns_error(self):
        r = self.client.get("/api/storage_items/nope.txt")
        assert r.status_code == 200
        assert r.json()["error"] == "not_found"

    def test_delete_after_upload(self):
        payload = base64.b64encode(b"delete me").decode()
        self.client.post(
            "/api/storage_items",
            json={
                "key": "rm.txt",
                "data_b64": payload,
            },
        )

        r = self.client.delete("/api/storage_items/rm.txt")
        assert r.status_code == 204 or r.status_code == 200
        # Verify deleted
        r2 = self.client.get("/api/storage_items/rm.txt/exists")
        assert r2.json()["exists"] is False

    def test_delete_nonexistent(self):
        r = self.client.delete("/api/storage_items/nope.txt")
        body = r.json()
        assert body["deleted"] is False

    def test_exists_check(self):
        r = self.client.get("/api/storage_items/absent/exists")
        assert r.json()["exists"] is False

        payload = base64.b64encode(b"here").decode()
        self.client.post(
            "/api/storage_items",
            json={
                "key": "present.txt",
                "data_b64": payload,
            },
        )
        r = self.client.get("/api/storage_items/present.txt/exists")
        assert r.json()["exists"] is True

    def test_full_lifecycle(self):
        """Upload → verify exists → download → delete → verify gone."""
        data = b"lifecycle integration test"
        payload = base64.b64encode(data).decode()

        # Upload
        r = self.client.post(
            "/api/storage_items",
            json={
                "key": "lifecycle.bin",
                "data_b64": payload,
                "content_type": "application/octet-stream",
            },
        )
        assert r.status_code == 201
        assert r.json()["key"] == "lifecycle.bin"

        # Verify exists
        r = self.client.get("/api/storage_items/lifecycle.bin/exists")
        assert r.json()["exists"] is True

        # Download and verify content
        r = self.client.get("/api/storage_items/lifecycle.bin")
        assert base64.b64decode(r.json()["data_b64"]) == data

        # Delete
        self.client.delete("/api/storage_items/lifecycle.bin")

        # Verify gone
        r = self.client.get("/api/storage_items/lifecycle.bin/exists")
        assert r.json()["exists"] is False

        r = self.client.get("/api/storage_items/lifecycle.bin")
        assert r.json()["error"] == "not_found"


# ---------------------------------------------------------------------------
# HTTP integration: metadata and content types
# ---------------------------------------------------------------------------


class TestStorageHTTPMetadata:
    """Storage metadata is correctly returned through HTTP."""

    def setup_method(self):
        _storage.clear()
        self.app = make_public_app(
            "storage_meta",
            stacks=[StorageItem],
            prefix="/api",
        )
        self.client = TestClient(self.app.app)

    def test_content_type_preserved(self):
        payload = base64.b64encode(b"{}").decode()
        r = self.client.post(
            "/api/storage_items",
            json={
                "key": "data.json",
                "data_b64": payload,
                "content_type": "application/json",
            },
        )
        assert r.json()["content_type"] == "application/json"

    def test_size_correct(self):
        data = b"x" * 1024
        payload = base64.b64encode(data).decode()
        r = self.client.post(
            "/api/storage_items",
            json={
                "key": "big.bin",
                "data_b64": payload,
            },
        )
        assert r.json()["size"] == 1024

    def test_url_generation(self):
        payload = base64.b64encode(b"img").decode()
        r = self.client.post(
            "/api/storage_items",
            json={
                "key": "photo.jpg",
                "data_b64": payload,
                "content_type": "image/jpeg",
            },
        )
        assert r.json()["url"] == "/files/photo.jpg"


# ---------------------------------------------------------------------------
# Direct MemoryStorage checks (backend correctness)
# ---------------------------------------------------------------------------


class TestMemoryStorageBackend:
    """MemoryStorage backend works correctly (direct API)."""

    @pytest.mark.asyncio
    async def test_save_and_get(self):
        storage = MemoryStorage(policy=_UPLOAD_POLICY)
        stored = await storage.save("test.txt", io.BytesIO(b"hello"), "text/plain")
        assert isinstance(stored, StoredFile)
        assert stored.key == "test.txt"
        assert stored.size == 5
        content = await storage.get("test.txt")
        assert content == b"hello"

    @pytest.mark.asyncio
    async def test_etag_generated(self):
        storage = MemoryStorage(policy=_UPLOAD_POLICY)
        stored = await storage.save("e.txt", io.BytesIO(b"etag"), "text/plain")
        assert stored.etag is not None
        assert len(stored.etag) > 0

    @pytest.mark.asyncio
    async def test_clear(self):
        storage = MemoryStorage(policy=_UPLOAD_POLICY)
        await storage.save("a.txt", io.BytesIO(b"a"), "text/plain")
        await storage.save("b.txt", io.BytesIO(b"b"), "text/plain")
        assert len(storage.files) == 2
        storage.clear()
        assert len(storage.files) == 0

    @pytest.mark.asyncio
    async def test_rejects_oversized_payload(self):
        storage = MemoryStorage(policy=UploadPolicy(max_bytes=2))
        with pytest.raises(ValueError, match="File too large"):
            await storage.save("big.txt", io.BytesIO(b"abcdef"), "text/plain")


# ---------------------------------------------------------------------------
# UploadFile checks
# ---------------------------------------------------------------------------


class TestUploadFile:
    """UploadFile provides clean interface for uploaded files."""

    @pytest.mark.asyncio
    async def test_read(self):
        f = UploadFile(
            filename="test.txt",
            content_type="text/plain",
            file=io.BytesIO(b"upload content"),
        )
        content = await f.read()
        assert content == b"upload content"

    @pytest.mark.asyncio
    async def test_read_caches(self):
        f = UploadFile(
            filename="cached.txt",
            content_type="text/plain",
            file=io.BytesIO(b"cached"),
        )
        first = await f.read()
        second = await f.read()
        assert first == second == b"cached"

    def test_read_sync(self):
        f = UploadFile(
            filename="sync.txt",
            content_type="text/plain",
            file=io.BytesIO(b"sync data"),
        )
        assert f.read_sync() == b"sync data"

    def test_attributes(self):
        f = UploadFile(
            filename="photo.jpg",
            content_type="image/jpeg",
            file=io.BytesIO(b""),
            size=1024,
        )
        assert f.filename == "photo.jpg"
        assert f.content_type == "image/jpeg"
        assert f.size == 1024


# ---------------------------------------------------------------------------
# Multipart upload binding through the Starlette adapter
# ---------------------------------------------------------------------------


class TestMultipartUploadBinding:
    """Starlette multipart form data is bound to stackemic.storage.UploadFile."""

    def setup_method(self):
        self.app = make_public_app(
            "multipart_test",
            stacks=[MultipartItem],
            prefix="/api",
        )
        self.client = TestClient(self.app.app, raise_server_exceptions=False)

    def test_multipart_upload_file(self):
        content = b"hello from multipart"
        r = self.client.post(
            "/api/multipart_items/upload",
            data={"description": "test upload"},
            files={"file": ("test.txt", content, "text/plain")},
        )
        assert r.status_code == 201, r.text
        body = r.json()
        assert body["filename"] == "test.txt"
        assert body["size"] == len(content)
        assert body["content_type"] == "text/plain"
        assert body["description"] == "test upload"
        assert body["filename"] == "test.txt"

    def test_multipart_upload_large_file(self):
        content = b"x" * 65536
        r = self.client.post(
            "/api/multipart_items/upload",
            files={"file": ("large.bin", content, "application/octet-stream")},
        )
        assert r.status_code == 201, r.text
        body = r.json()
        assert body["filename"] == "large.bin"
        assert body["size"] == 65536
        assert body["content_type"] == "application/octet-stream"

    def test_multipart_with_nonfile_fields_and_files(self):
        content = b"binary payload"
        r = self.client.post(
            "/api/multipart_items/upload",
            data={"description": "my description"},
            files={"file": ("data.bin", content, "application/octet-stream")},
        )
        assert r.status_code == 201, r.text
        body = r.json()
        assert body["filename"] == "data.bin"
        assert body["size"] == len(content)
        assert body["description"] == "my description"

    def test_multipart_single_file_in_list(self):
        r = self.client.post(
            "/api/multipart_items/upload-multiple",
            files={"files": ("only.txt", b"only", "text/plain")},
        )
        assert r.status_code == 201, r.text
        assert r.json()["files"] == [
            {"filename": "only.txt", "size": 4, "content_type": "text/plain"}
        ]

    def test_multipart_multiple_files_same_field(self):
        r = self.client.post(
            "/api/multipart_items/upload-multiple",
            files=[
                ("files", ("a.txt", b"aaa", "text/plain")),
                ("files", ("b.txt", b"bbb", "text/plain")),
            ],
        )
        assert r.status_code == 201, r.text
        body = r.json()
        assert len(body["files"]) == 2
        assert body["files"][0]["filename"] == "a.txt"
        assert body["files"][0]["size"] == 3
        assert body["files"][1]["filename"] == "b.txt"
        assert body["files"][1]["size"] == 3

    def test_multipart_only_text_fields(self):
        r = self.client.post(
            "/api/multipart_items/upload",
            data={"description": "no files here"},
        )
        assert r.status_code >= 400, r.text
