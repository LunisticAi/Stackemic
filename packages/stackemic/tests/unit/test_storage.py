"""Unit tests for storage module."""

import asyncio
import sys
from datetime import datetime, timedelta, timezone
from io import BytesIO
from types import ModuleType

import pytest
from stackemic.storage import (
    MemoryStorage,
    S3Storage,
    StoredFile,
    UploadFile,
    UploadPolicy,
    validate_upload,
)


class TestUploadFile:
    """Tests for UploadFile class."""

    def test_upload_file_creation(self):
        """Test creating an UploadFile instance."""
        file_data = BytesIO(b"test content")
        upload = UploadFile(
            filename="test.txt",
            content_type="text/plain",
            file=file_data,
        )

        assert upload.filename == "test.txt"
        assert upload.content_type == "text/plain"
        assert upload.file is file_data

    def test_safe_filename(self):
        """Test safe_filename sanitizes dangerous characters."""
        upload = UploadFile(
            filename="../../../etc/passwd",
            content_type="text/plain",
            file=BytesIO(b""),
        )

        safe = upload.safe_filename
        assert ".." not in safe
        assert "/" not in safe

    def test_safe_filename_preserves_extension(self):
        """Test safe_filename keeps file extension."""
        upload = UploadFile(
            filename="my file (1).jpg",
            content_type="image/png",
            file=BytesIO(b""),
        )

        safe = upload.safe_filename
        assert safe.endswith(".jpg")

    def test_safe_filename_handles_empty(self):
        """Test safe_filename with empty filename returns empty."""
        upload = UploadFile(
            filename="",
            content_type="text/plain",
            file=BytesIO(b""),
        )

        # Empty filename returns empty safe_filename
        assert upload.safe_filename == ""

    def test_extension_property(self):
        """Test extension property."""
        upload = UploadFile(
            filename="document.pdf",
            content_type="application/pdf",
            file=BytesIO(b""),
        )

        assert upload.extension == ".pdf"

    def test_extension_lowercase(self):
        """Test extension is lowercase."""
        upload = UploadFile(
            filename="image.PNG",
            content_type="image/png",
            file=BytesIO(b""),
        )

        assert upload.extension == ".png"

    def test_is_image(self):
        """Test is_image property."""
        image = UploadFile("test.jpg", "image/jpeg", BytesIO(b""))
        text = UploadFile("test.txt", "text/plain", BytesIO(b""))

        assert image.is_image is True
        assert text.is_image is False

    def test_is_image_various_types(self):
        """Test is_image for various image types."""
        for content_type in ["image/png", "image/gif", "image/webp"]:
            upload = UploadFile("test", content_type, BytesIO(b""))
            assert upload.is_image is True

        svg_upload = UploadFile("logo.svg", "image/svg+xml", BytesIO(b""))
        assert svg_upload.is_image is False

    def test_size_property(self):
        """Test size property when provided."""
        content = b"hello world"
        upload = UploadFile("test.txt", "text/plain", BytesIO(content), size=len(content))

        assert upload.size == len(content)

    def test_read_sync(self):
        """Test synchronous read."""
        content = b"file content"
        upload = UploadFile("test.txt", "text/plain", BytesIO(content))

        data = upload.read_sync()
        assert data == content

    def test_read_async(self):
        """Test async read."""
        content = b"async content"
        upload = UploadFile("test.txt", "text/plain", BytesIO(content))

        data = asyncio.get_event_loop().run_until_complete(upload.read())
        assert data == content

    def test_rewind(self):
        """Test rewind resets file position."""
        content = b"seekable content"
        upload = UploadFile("test.txt", "text/plain", BytesIO(content))

        # Read once
        upload.read_sync()
        # Seek back
        asyncio.get_event_loop().run_until_complete(upload.rewind())
        # Read again
        data = upload.read_sync()
        assert data == content

    def test_legacy_save_helpers_removed(self):
        """Legacy save helpers are removed."""
        upload = UploadFile("test.txt", "text/plain", BytesIO(b"x"))
        assert not hasattr(upload, "save")
        assert not hasattr(upload, "save_sync")

    def test_from_bytes_factory(self):
        """Test UploadFile.from_bytes factory method."""
        content = b"test content"
        upload = UploadFile.from_bytes(content, "test.txt", "text/plain")

        assert upload.filename == "test.txt"
        assert upload.content_type == "text/plain"
        assert upload.size == len(content)
        assert upload.read_sync() == content


class TestValidateUpload:
    """Tests for validate_upload function."""

    def test_validate_allowed_extensions(self):
        """Test validating allowed extensions."""
        upload = UploadFile("test.jpg", "image/jpeg", BytesIO(b"\xff\xd8\xff\xe0"), size=100)
        policy = UploadPolicy(max_bytes=1024, allowed_extensions=(".jpg", ".png"))

        # Should not raise
        validate_upload(upload, policy)

    def test_validate_disallowed_extension(self):
        """Test rejecting disallowed extension."""
        upload = UploadFile("test.exe", "application/exe", BytesIO(b""), size=100)
        policy = UploadPolicy(max_bytes=1024, allowed_extensions=(".jpg", ".png"))

        with pytest.raises(ValueError, match="Invalid file extension"):
            validate_upload(upload, policy)

    def test_validate_max_size(self):
        """Test validating max file size."""
        policy = UploadPolicy(max_bytes=1000)
        small = UploadFile("small.jpg", "image/jpeg", BytesIO(b"\xff\xd8\xff\xe0"), size=100)
        large = UploadFile("large.jpg", "image/jpeg", BytesIO(b"\xff\xd8\xff\xe0"), size=10000)

        # Should not raise
        validate_upload(small, policy)

        # Should raise
        with pytest.raises(ValueError, match="File too large"):
            validate_upload(large, policy)

    def test_validate_upload_unsupported_extension_rejected(self):
        upload = UploadFile("test.bin", "application/octet-stream", BytesIO(b"\x00" * 8), size=8)
        policy = UploadPolicy(max_bytes=1024)

        with pytest.raises(ValueError, match="upload_content_unsupported"):
            validate_upload(upload, policy)

    def test_validate_upload_blocked_svg_rejected(self):
        upload = UploadFile("logo.svg", "image/svg+xml", BytesIO(b"<svg></svg>"), size=11)
        policy = UploadPolicy(
            max_bytes=1024, allowed_extensions=(".svg",), allowed_types=("image/svg+xml",)
        )

        with pytest.raises(ValueError, match="upload_content_unsupported"):
            validate_upload(upload, policy)

    def test_validate_upload_blocked_html_rejected(self):
        upload = UploadFile("index.html", "text/html", BytesIO(b"<html></html>"), size=13)
        policy = UploadPolicy(
            max_bytes=1024, allowed_extensions=(".html",), allowed_types=("text/html",)
        )

        with pytest.raises(ValueError, match="upload_content_unsupported"):
            validate_upload(upload, policy)

    def test_validate_content_types(self):
        """Test validating content types."""
        upload = UploadFile("test.jpg", "image/jpeg", BytesIO(b"\xff\xd8\xff\xe0"), size=100)
        policy = UploadPolicy(max_bytes=1024, allowed_types=("image/jpeg", "image/png"))

        # Should not raise
        validate_upload(upload, policy)

        # Should raise for wrong type
        with pytest.raises(ValueError, match="Invalid content type"):
            validate_upload(upload, UploadPolicy(max_bytes=1024, allowed_types=("text/plain",)))

    def test_validate_multiple_rules(self):
        """Test validating multiple rules together."""
        upload = UploadFile(
            "test.jpg",
            "image/jpeg",
            BytesIO(b"\xff\xd8\xff\xe0" + b"x" * 496),
            size=500,
        )
        policy = UploadPolicy(
            max_bytes=1000, allowed_extensions=(".jpg",), allowed_types=("image/jpeg",)
        )

        # Passes all
        validate_upload(upload, policy)

        # Fails size
        with pytest.raises(ValueError, match="File too large"):
            validate_upload(
                upload,
                UploadPolicy(
                    max_bytes=100, allowed_extensions=(".jpg",), allowed_types=("image/jpeg",)
                ),
            )

    def test_validate_upload_signature_mismatch_rejected_and_stream_reevaluatable(self):
        upload = UploadFile("test.jpg", "image/jpeg", BytesIO(b"not-a-real-jpg"))
        with pytest.raises(ValueError, match="upload_content_mismatch"):
            validate_upload(
                upload,
                UploadPolicy(
                    max_bytes=1024, allowed_extensions=(".jpg",), allowed_types=("image/jpeg",)
                ),
            )

        assert upload.read_sync() == b"not-a-real-jpg"

    def test_validate_upload_gif_supported(self):
        upload = UploadFile("image.gif", "image/gif", BytesIO(b"GIF87a" + b"payload"), size=8)
        policy = UploadPolicy(
            max_bytes=1024, allowed_extensions=(".gif",), allowed_types=("image/gif",)
        )

        validate_upload(upload, policy)

    def test_validate_upload_webp_supported(self):
        upload = UploadFile(
            "image.webp", "image/webp", BytesIO(b"RIFF0000WEBP" + b"payload"), size=12
        )
        policy = UploadPolicy(
            max_bytes=1024, allowed_extensions=(".webp",), allowed_types=("image/webp",)
        )

        validate_upload(upload, policy)

    def test_validate_upload_rewind_compatibility_on_signature_path(self):
        file_bytes = b"\xff\xd8\xff\xe0" + b"x" * 100
        upload = UploadFile("test.jpeg", "image/jpeg", BytesIO(file_bytes))
        validate_upload(
            upload,
            UploadPolicy(
                max_bytes=1024, allowed_extensions=(".jpeg",), allowed_types=("image/jpeg",)
            ),
        )

        assert upload.read_sync() == file_bytes


class TestStoredFile:
    """Tests for StoredFile dataclass."""

    def test_stored_file_creation(self):
        """Test creating StoredFile."""
        stored = StoredFile(
            key="uploads/test.jpg",
            url="/files/uploads/test.jpg",
            size=1024,
            content_type="image/jpeg",
        )

        assert stored.key == "uploads/test.jpg"
        assert stored.url == "/files/uploads/test.jpg"
        assert stored.size == 1024
        assert stored.content_type == "image/jpeg"


class TestMemoryStorage:
    """Tests for MemoryStorage backend."""

    @pytest.fixture
    def storage(self):
        """Create MemoryStorage instance."""
        return MemoryStorage(policy=UploadPolicy(max_bytes=1024 * 1024 * 1024))

    def test_save_file(self, storage):
        """Test saving file to memory."""
        data = BytesIO(b"test content")

        result = asyncio.get_event_loop().run_until_complete(
            storage.save("test.txt", data, "text/plain")
        )

        assert isinstance(result, StoredFile)
        assert result.key == "test.txt"
        assert result.size == 12
        assert result.etag is not None
        assert len(result.etag) == 64

    def test_get_file(self, storage):
        """Test retrieving file from memory."""
        data = BytesIO(b"test content")
        asyncio.get_event_loop().run_until_complete(storage.save("test.txt", data, "text/plain"))

        retrieved = asyncio.get_event_loop().run_until_complete(storage.get("test.txt"))

        assert retrieved == b"test content"

    def test_get_nonexistent(self, storage):
        """Test getting nonexistent file."""
        result = asyncio.get_event_loop().run_until_complete(storage.get("nonexistent.txt"))

        assert result is None

    def test_delete_file(self, storage):
        """Test deleting file."""
        data = BytesIO(b"test content")
        asyncio.get_event_loop().run_until_complete(storage.save("test.txt", data, "text/plain"))

        result = asyncio.get_event_loop().run_until_complete(storage.delete("test.txt"))

        assert result is True

        # Verify deleted
        retrieved = asyncio.get_event_loop().run_until_complete(storage.get("test.txt"))
        assert retrieved is None

    def test_delete_nonexistent(self, storage):
        """Test deleting nonexistent file."""
        result = asyncio.get_event_loop().run_until_complete(storage.delete("nonexistent.txt"))

        assert result is False

    def test_exists(self, storage):
        """Test checking file existence."""
        data = BytesIO(b"content")
        asyncio.get_event_loop().run_until_complete(storage.save("exists.txt", data, "text/plain"))

        assert asyncio.get_event_loop().run_until_complete(storage.exists("exists.txt")) is True
        assert asyncio.get_event_loop().run_until_complete(storage.exists("missing.txt")) is False

    def test_get_url(self, storage):
        """Test getting URL for file."""
        data = BytesIO(b"content")
        asyncio.get_event_loop().run_until_complete(storage.save("test.txt", data, "text/plain"))

        url = asyncio.get_event_loop().run_until_complete(storage.get_url("test.txt"))

        assert url is not None
        assert "test.txt" in url

    def test_clear(self, storage):
        """Test clearing all files."""
        asyncio.get_event_loop().run_until_complete(
            storage.save("file1.txt", BytesIO(b"1"), "text/plain")
        )
        asyncio.get_event_loop().run_until_complete(
            storage.save("file2.txt", BytesIO(b"2"), "text/plain")
        )

        storage.clear()

        assert asyncio.get_event_loop().run_until_complete(storage.exists("file1.txt")) is False
        assert asyncio.get_event_loop().run_until_complete(storage.exists("file2.txt")) is False


class TestNoLocalDiskBackend:
    """Local files go through the application files API, not a storage backend."""

    def test_storage_exports_no_local_backend(self):
        import stackemic.storage as storage
        import stackemic.storage.backends as backends

        assert not hasattr(storage, "LocalStorage")
        assert not hasattr(backends, "LocalStorage")
        assert "LocalStorage" not in storage.__all__
        assert "LocalStorage" not in backends.__all__

    def test_the_local_backend_module_is_gone(self):
        import importlib

        with pytest.raises(ModuleNotFoundError):
            importlib.import_module("stackemic.storage.backends.local")


class TestStoragePatterns:
    """Tests for common storage patterns."""

    def test_upload_and_serve_pattern(self):
        """Test typical upload and serve pattern."""
        storage = MemoryStorage(policy=UploadPolicy(max_bytes=1024 * 1024 * 1024))

        # Simulate file upload
        upload = UploadFile(
            filename="avatar.png",
            content_type="image/png",
            file=BytesIO(b"PNG image data"),
        )

        # Save with custom key
        async def save_avatar(user_id, upload):
            key = f"avatars/{user_id}/{upload.safe_filename}"
            return await storage.save(key, upload.file, upload.content_type)

        result = asyncio.get_event_loop().run_until_complete(save_avatar(123, upload))

        assert "avatars/123" in result.key
        assert result.content_type == "image/png"

    def test_image_validation_pattern(self):
        """Test typical image upload validation."""
        upload = UploadFile(
            filename="photo.jpg",
            content_type="image/jpeg",
            file=BytesIO(b"\xff\xd8\xff\xe0\x00\x10JFIF\x00" + b"x" * 499989),
            size=500000,
        )

        # Validate as image - should not raise
        if upload.is_image:
            validate_upload(
                upload,
                UploadPolicy(
                    max_bytes=5_000_000,
                    allowed_extensions=(".jpg", ".jpeg", ".png", ".gif"),
                ),
            )

    def test_document_storage_pattern(self):
        """Test document storage with metadata."""
        storage = MemoryStorage(policy=UploadPolicy(max_bytes=1024 * 1024 * 1024))

        upload = UploadFile(
            filename="report.pdf",
            content_type="application/pdf",
            file=BytesIO(b"PDF content"),
        )

        async def store_document(upload, metadata):
            stored = await storage.save(
                f"documents/{upload.safe_filename}",
                upload.file,
                upload.content_type,
            )
            return {
                "file": stored,
                "metadata": metadata,
            }

        result = asyncio.get_event_loop().run_until_complete(
            store_document(upload, {"title": "Q4 Report", "author": "Admin"})
        )

        assert result["file"].content_type == "application/pdf"
        assert result["metadata"]["title"] == "Q4 Report"


class TestS3Storage:
    @pytest.fixture
    def fake_s3(self, monkeypatch):
        class FakeClient:
            def __init__(self):
                self.objects = {}
                self.object_metadata = {}
                self.last_modified = {}
                self.upload_read_sizes = []
                self.presigned_posts = []
                self.puts = []
                self.client_kwargs = {}
                self.put_error = None
                self.put_commits_before_error = False
                self.head_calls = []
                self.race_key = None
                self.delete_error = None
                self.delete_errors = {}
                self.replace_before_conditional_delete = None
                self.response_bodies = []

            def upload_fileobj(self, fileobj, bucket, key, ExtraArgs=None):
                chunks = []
                while True:
                    chunk = fileobj.read(3)
                    self.upload_read_sizes.append(len(chunk))
                    if not chunk:
                        break
                    chunks.append(chunk)
                self.objects[key] = b"".join(chunks)
                self.object_metadata[key] = {
                    "ContentLength": len(self.objects[key]),
                    "ContentType": (ExtraArgs or {}).get("ContentType"),
                    "Metadata": (ExtraArgs or {}).get("Metadata", {}),
                }

            def head_object(self, Bucket, Key):
                self.head_calls.append({"Bucket": Bucket, "Key": Key})
                if Key not in self.objects:
                    if self.race_key == Key:
                        self.objects[Key] = b"concurrent"
                        self.race_key = None
                    raise FakeClientError({"Error": {"Code": "NoSuchKey"}}, "HeadObject")
                return self.object_metadata.get(Key, {})

            def get_object(self, Bucket, Key, **_kwargs):
                if Key not in self.objects:
                    raise FakeClientError({"Error": {"Code": "NoSuchKey"}}, "GetObject")
                body = BytesIO(self.objects[Key])
                self.response_bodies.append(body)
                return {"Body": body}

            def delete_object(self, Bucket, Key, IfMatch=None):
                if Key in self.delete_errors:
                    raise self.delete_errors[Key]
                if self.delete_error is not None:
                    raise self.delete_error
                if IfMatch is not None and self.replace_before_conditional_delete == Key:
                    self.objects[Key] = b"%PDF-concurrent-replacement"
                    self.object_metadata[Key] = {
                        "ContentLength": 27,
                        "ContentType": "application/pdf",
                        "Metadata": {},
                        "ETag": '"replacement-etag"',
                    }
                    self.replace_before_conditional_delete = None
                current_etag = str(self.object_metadata.get(Key, {}).get("ETag", ""))
                if IfMatch is not None and current_etag != IfMatch:
                    raise FakeClientError(
                        {"Error": {"Code": "PreconditionFailed"}},
                        "DeleteObject",
                    )
                self.objects.pop(Key, None)
                self.object_metadata.pop(Key, None)
                self.last_modified.pop(Key, None)
                return {}

            def generate_presigned_url(self, *_args, **_kwargs):
                return "https://signed.example/url"

            def generate_presigned_post(self, bucket, key, **kwargs):
                self.presigned_posts.append({"bucket": bucket, "key": key, **kwargs})
                return {
                    "url": "https://signed.example/upload",
                    "fields": dict(kwargs.get("Fields", {})),
                }

            def copy_object(self, Bucket, CopySource, Key, **_kwargs):
                source = CopySource["Key"]
                self.objects[Key] = self.objects[source]
                self.object_metadata[Key] = dict(self.object_metadata[source])
                return {}

            def list_objects_v2(self, Bucket, Prefix, MaxKeys, **_kwargs):
                keys = [key for key in self.objects if key.startswith(Prefix)][:MaxKeys]
                return {
                    "Contents": [
                        {
                            "Key": key,
                            "LastModified": self.last_modified.get(
                                key,
                                datetime.now(timezone.utc),
                            ),
                        }
                        for key in keys
                    ],
                    "IsTruncated": False,
                }

            def put_object(self, Bucket, Key, Body, **kwargs):
                self.puts.append({"Bucket": Bucket, "Key": Key, **kwargs})
                if self.race_key == Key:
                    self.objects[Key] = b"concurrent"
                    self.race_key = None
                if kwargs.get("IfNoneMatch") == "*" and Key in self.objects:
                    raise FakeClientError(
                        {"Error": {"Code": "PreconditionFailed"}},
                        "PutObject",
                    )
                if self.put_error is not None and not self.put_commits_before_error:
                    raise self.put_error
                if hasattr(Body, "read"):
                    chunks = []
                    while True:
                        chunk = Body.read(3)
                        self.upload_read_sizes.append(len(chunk))
                        if not chunk:
                            break
                        chunks.append(chunk)
                    body = b"".join(chunks)
                else:
                    body = bytes(Body)
                self.objects[Key] = body
                self.object_metadata[Key] = {
                    "ContentLength": len(body),
                    "ContentType": kwargs.get("ContentType"),
                    "Metadata": kwargs.get("Metadata", {}),
                    "ETag": '"published-etag"',
                }
                if self.put_error is not None:
                    raise self.put_error
                return {}

        class FakeClientError(Exception):
            def __init__(self, response, operation_name):
                super().__init__(operation_name)
                self.response = response

        class FakeBotoCoreError(Exception):
            pass

        fake_client = FakeClient()
        fake_client.boto_error_type = FakeBotoCoreError
        fake_boto3 = ModuleType("boto3")

        def client(*_args, **kwargs):
            fake_client.client_kwargs = kwargs
            return fake_client

        fake_boto3.client = client
        fake_botocore = ModuleType("botocore")
        fake_botocore_config = ModuleType("botocore.config")

        class FakeConfig:
            def __init__(self, **kwargs):
                self.kwargs = kwargs

        fake_botocore_config.Config = FakeConfig
        fake_botocore_exceptions = ModuleType("botocore.exceptions")
        fake_botocore_exceptions.BotoCoreError = FakeBotoCoreError
        fake_botocore_exceptions.ClientError = FakeClientError

        monkeypatch.setitem(sys.modules, "boto3", fake_boto3)
        monkeypatch.setitem(sys.modules, "botocore", fake_botocore)
        monkeypatch.setitem(sys.modules, "botocore.config", fake_botocore_config)
        monkeypatch.setitem(sys.modules, "botocore.exceptions", fake_botocore_exceptions)
        return fake_client

    @pytest.mark.asyncio
    async def test_chunked_read_sha256_and_size_limit_enforced(self, fake_s3):
        storage = S3Storage(
            bucket="bucket",
            policy=UploadPolicy(max_bytes=8, chunk_size=3),
        )

        stored = await storage.save("obj.txt", BytesIO(b"12345678"), "text/plain")
        assert stored.size == 8
        assert len(stored.etag or "") == 64
        assert len(fake_s3.upload_read_sizes) > 2
        assert fake_s3.upload_read_sizes[-1] == 0

        with pytest.raises(ValueError, match="File too large"):
            await storage.save("too-big.txt", BytesIO(b"123456789"), "text/plain")

    @pytest.mark.asyncio
    async def test_overwrite_rejection_by_default(self, fake_s3):
        storage = S3Storage(
            bucket="bucket",
            policy=UploadPolicy(max_bytes=32),
        )
        await storage.save("exists.txt", BytesIO(b"v1"), "text/plain")
        with pytest.raises(ValueError, match="overwrite"):
            await storage.save("exists.txt", BytesIO(b"v2"), "text/plain")

        assert fake_s3.puts[-1]["IfNoneMatch"] == "*"
        assert fake_s3.head_calls == []

    @pytest.mark.asyncio
    async def test_no_overwrite_remains_atomic_when_competing_writer_wins(self, fake_s3):
        storage = S3Storage(
            bucket="bucket",
            policy=UploadPolicy(max_bytes=32),
        )
        fake_s3.race_key = "race.txt"

        with pytest.raises(ValueError, match="overwrite"):
            await storage.save("race.txt", BytesIO(b"ours"), "text/plain")

        assert fake_s3.objects["race.txt"] == b"concurrent"
        assert fake_s3.puts[-1]["IfNoneMatch"] == "*"
        assert fake_s3.head_calls == []

    @pytest.mark.asyncio
    async def test_no_overwrite_conditional_put_preserves_upload_metadata(self, fake_s3):
        storage = S3Storage(
            bucket="bucket",
            default_acl="private",
            policy=UploadPolicy(max_bytes=32),
        )

        stored = await storage.save(
            "metadata.txt",
            BytesIO(b"payload"),
            "text/plain",
            metadata={"source": "test"},
        )

        assert fake_s3.objects["metadata.txt"] == b"payload"
        assert stored.size == 7
        assert fake_s3.puts[-1] == {
            "Bucket": "bucket",
            "Key": "metadata.txt",
            "ContentType": "text/plain",
            "ACL": "private",
            "Metadata": {"source": "test"},
            "IfNoneMatch": "*",
        }

    def test_client_timeouts_and_retries_are_bounded(self, fake_s3):
        S3Storage(
            bucket="bucket",
            policy=UploadPolicy(max_bytes=32),
            connect_timeout=2,
            read_timeout=4,
            max_attempts=2,
        )

        assert fake_s3.client_kwargs["config"].kwargs == {
            "connect_timeout": 2.0,
            "read_timeout": 4.0,
            "retries": {"mode": "standard", "total_max_attempts": 2},
        }

    @pytest.mark.asyncio
    async def test_presigned_upload_is_exact_and_quarantined(self, fake_s3):
        storage = S3Storage(
            bucket="bucket",
            policy=UploadPolicy(
                max_bytes=32,
                allowed_types=("application/pdf",),
                allowed_extensions=("pdf",),
            ),
        )

        upload = await storage.get_upload_url("docs/report.pdf", "application/pdf")

        assert upload["target_key"] == "docs/report.pdf"
        assert upload["upload_key"].startswith(".stackemic-quarantine/")
        signed = fake_s3.presigned_posts[-1]
        assert signed["key"] == upload["upload_key"]
        assert {"key": upload["upload_key"]} in signed["Conditions"]
        assert {"Content-Type": "application/pdf"} in signed["Conditions"]
        assert ["content-length-range", 1, 32] in signed["Conditions"]

    @pytest.mark.asyncio
    async def test_quarantine_namespace_is_hidden_from_generic_storage_apis(self, fake_s3):
        storage = S3Storage(bucket="bucket", policy=UploadPolicy(max_bytes=32))
        upload_key = ".stackemic-quarantine/unvalidated"
        fake_s3.objects[upload_key] = b"<script>unvalidated</script>"

        with pytest.raises(ValueError, match="internal"):
            await storage.get(upload_key)
        with pytest.raises(ValueError, match="internal"):
            await storage.get_url(upload_key)
        with pytest.raises(ValueError, match="internal"):
            await storage.exists(upload_key)
        with pytest.raises(ValueError, match="internal"):
            await storage.delete(upload_key)
        with pytest.raises(ValueError, match="internal"):
            await storage.save(upload_key, BytesIO(b"data"))
        with pytest.raises(ValueError, match="internal"):
            await storage.copy(upload_key, "published.pdf")
        with pytest.raises(ValueError, match="internal"):
            await storage.copy("published.pdf", upload_key)
        with pytest.raises(ValueError, match="internal"):
            await storage.list_files(upload_key)

        assert upload_key not in await storage.list_files()

    @pytest.mark.asyncio
    async def test_listing_skips_one_hidden_quarantine_page(self, fake_s3):
        storage = S3Storage(bucket="bucket", policy=UploadPolicy(max_bytes=32))
        calls = []

        def paged_list(**kwargs):
            calls.append(kwargs)
            if len(calls) == 1:
                return {
                    "Contents": [
                        {"Key": ".stackemic-quarantine/one"},
                        {"Key": ".stackemic-quarantine/two"},
                    ],
                    "IsTruncated": True,
                    "NextContinuationToken": "next",
                }
            return {
                "Contents": [{"Key": "public-one.pdf"}, {"Key": "public-two.pdf"}],
                "IsTruncated": False,
            }

        fake_s3.list_objects_v2 = paged_list

        assert await storage.list_files(max_keys=2) == [
            "public-one.pdf",
            "public-two.pdf",
        ]
        assert len(calls) == 2

    @pytest.mark.asyncio
    async def test_listing_scan_stops_after_two_hidden_pages(self, fake_s3):
        storage = S3Storage(bucket="bucket", policy=UploadPolicy(max_bytes=32))
        calls = []

        def hidden_pages(**kwargs):
            calls.append(kwargs)
            return {
                "Contents": [
                    {"Key": f".stackemic-quarantine/{len(calls)}-one"},
                    {"Key": f".stackemic-quarantine/{len(calls)}-two"},
                ],
                "IsTruncated": True,
                "NextContinuationToken": f"page-{len(calls) + 1}",
            }

        fake_s3.list_objects_v2 = hidden_pages

        assert await storage.list_files(max_keys=2) == []
        assert len(calls) == 2

    @pytest.mark.asyncio
    async def test_presigned_upload_rejects_overwrite_before_signing(self, fake_s3):
        storage = S3Storage(bucket="bucket", policy=UploadPolicy(max_bytes=32))
        fake_s3.objects["exists.pdf"] = b"%PDF-existing"

        with pytest.raises(ValueError, match="overwrite"):
            await storage.get_upload_url("exists.pdf", "application/pdf")

        assert fake_s3.presigned_posts == []

    @pytest.mark.asyncio
    async def test_presigned_upload_rejects_invalid_type_and_extension(self, fake_s3):
        storage = S3Storage(
            bucket="bucket",
            policy=UploadPolicy(
                max_bytes=32,
                allowed_types=("application/pdf",),
                allowed_extensions=("pdf",),
            ),
        )

        with pytest.raises(ValueError, match="Content type"):
            await storage.get_upload_url("docs/report.pdf", "text/html")
        with pytest.raises(ValueError, match="extension"):
            await storage.get_upload_url("docs/report.exe", "application/pdf")
        with pytest.raises(ValueError, match="canonical"):
            await storage.get_upload_url("docs/report.pdf ", "application/pdf")

        unrestricted = S3Storage(
            bucket="bucket",
            policy=UploadPolicy(max_bytes=32),
        )
        with pytest.raises(ValueError, match="content validation"):
            await unrestricted.get_upload_url("docs/report.txt", "text/plain")

        assert fake_s3.presigned_posts == []

    @pytest.mark.asyncio
    async def test_complete_upload_verifies_then_publishes(self, fake_s3):
        storage = S3Storage(bucket="bucket", policy=UploadPolicy(max_bytes=16))
        upload = await storage.get_upload_url("docs/report.pdf", "application/pdf")
        upload_key = upload["upload_key"]
        fake_s3.objects[upload_key] = b"%PDF-content"
        fake_s3.object_metadata[upload_key] = {
            "ContentLength": 12,
            "ContentType": "application/pdf",
            "Metadata": {"stackemic-target": "docs/report.pdf"},
            "ETag": '"source-etag"',
        }

        stored = await storage.complete_upload(upload_key)

        assert stored.key == "docs/report.pdf"
        assert fake_s3.objects["docs/report.pdf"] == b"%PDF-content"
        assert upload_key not in fake_s3.objects
        assert fake_s3.puts[-1]["IfNoneMatch"] == "*"

    @pytest.mark.asyncio
    async def test_complete_upload_rejects_oversize_and_cleans_quarantine(self, fake_s3):
        storage = S3Storage(bucket="bucket", policy=UploadPolicy(max_bytes=4))
        upload = await storage.get_upload_url("docs/report.pdf", "application/pdf")
        upload_key = upload["upload_key"]
        fake_s3.objects[upload_key] = b"%PDF-oversized"
        fake_s3.object_metadata[upload_key] = {
            "ContentLength": 14,
            "ContentType": "application/pdf",
            "Metadata": {"stackemic-target": "docs/report.pdf"},
        }

        with pytest.raises(ValueError, match="too large"):
            await storage.complete_upload(upload_key)

        assert upload_key not in fake_s3.objects
        assert "docs/report.pdf" not in fake_s3.objects

    @pytest.mark.asyncio
    async def test_complete_upload_rejects_signature_mismatch(self, fake_s3):
        storage = S3Storage(
            bucket="bucket",
            policy=UploadPolicy(
                max_bytes=32,
                allowed_types=("application/pdf",),
                allowed_extensions=("pdf",),
            ),
        )
        upload = await storage.get_upload_url("docs/report.pdf", "application/pdf")
        upload_key = upload["upload_key"]
        fake_s3.objects[upload_key] = b"<script>alert(1)</script>"
        fake_s3.object_metadata[upload_key] = {
            "ContentLength": 25,
            "ContentType": "application/pdf",
            "Metadata": {"stackemic-target": "docs/report.pdf"},
        }

        with pytest.raises(ValueError, match="content"):
            await storage.complete_upload(upload_key)

        assert fake_s3.response_bodies[-1].closed
        assert upload_key not in fake_s3.objects
        assert "docs/report.pdf" not in fake_s3.objects

    @pytest.mark.asyncio
    async def test_complete_upload_cleans_orphan_on_timeout_or_cancellation(self, fake_s3):
        class Cancelled(BaseException):
            pass

        storage = S3Storage(bucket="bucket", policy=UploadPolicy(max_bytes=16))
        upload = await storage.get_upload_url("docs/report.pdf", "application/pdf")
        upload_key = upload["upload_key"]
        fake_s3.objects[upload_key] = b"%PDF-content"
        fake_s3.object_metadata[upload_key] = {
            "ContentLength": 12,
            "ContentType": "application/pdf",
            "Metadata": {"stackemic-target": "docs/report.pdf"},
        }
        fake_s3.put_error = Cancelled()

        with pytest.raises(Cancelled):
            await storage.complete_upload(upload_key)

        assert upload_key not in fake_s3.objects
        assert "docs/report.pdf" not in fake_s3.objects

    @pytest.mark.asyncio
    async def test_complete_upload_maps_timeout_and_cleans_quarantine(self, fake_s3):
        storage = S3Storage(bucket="bucket", policy=UploadPolicy(max_bytes=16))
        upload = await storage.get_upload_url("docs/report.pdf", "application/pdf")
        upload_key = upload["upload_key"]
        fake_s3.objects[upload_key] = b"%PDF-content"
        fake_s3.object_metadata[upload_key] = {
            "ContentLength": 12,
            "ContentType": "application/pdf",
            "Metadata": {"stackemic-target": "docs/report.pdf"},
        }
        fake_s3.put_error = fake_s3.boto_error_type("read timeout")

        with pytest.raises(RuntimeError, match="s3_complete_upload_failed"):
            await storage.complete_upload(upload_key)

        assert upload_key not in fake_s3.objects
        assert "docs/report.pdf" not in fake_s3.objects

    @pytest.mark.asyncio
    async def test_complete_upload_removes_accepted_write_after_timeout(self, fake_s3):
        storage = S3Storage(bucket="bucket", policy=UploadPolicy(max_bytes=16))
        upload = await storage.get_upload_url("docs/report.pdf", "application/pdf")
        upload_key = upload["upload_key"]
        fake_s3.objects[upload_key] = b"%PDF-content"
        fake_s3.object_metadata[upload_key] = {
            "ContentLength": 12,
            "ContentType": "application/pdf",
            "Metadata": {"stackemic-target": "docs/report.pdf"},
        }
        fake_s3.put_commits_before_error = True
        fake_s3.put_error = fake_s3.boto_error_type("read timeout")

        with pytest.raises(RuntimeError, match="s3_complete_upload_failed"):
            await storage.complete_upload(upload_key)

        assert upload_key not in fake_s3.objects
        assert "docs/report.pdf" not in fake_s3.objects

    @pytest.mark.asyncio
    async def test_complete_upload_does_not_delete_concurrent_replacement(self, fake_s3):
        storage = S3Storage(bucket="bucket", policy=UploadPolicy(max_bytes=16))
        upload = await storage.get_upload_url("docs/report.pdf", "application/pdf")
        upload_key = upload["upload_key"]
        fake_s3.objects[upload_key] = b"%PDF-content"
        fake_s3.object_metadata[upload_key] = {
            "ContentLength": 12,
            "ContentType": "application/pdf",
            "Metadata": {"stackemic-target": "docs/report.pdf"},
        }
        original_delete = fake_s3.delete_object
        replacement_installed = False

        def racing_delete(*, Bucket, Key):
            nonlocal replacement_installed
            if Key == upload_key:
                if not replacement_installed:
                    fake_s3.objects["docs/report.pdf"] = b"%PDF-replacement"
                    fake_s3.object_metadata["docs/report.pdf"] = {
                        "ContentLength": 16,
                        "ContentType": "application/pdf",
                        "Metadata": {},
                    }
                    replacement_installed = True
                raise fake_s3.boto_error_type("quarantine delete timeout")
            return original_delete(Bucket=Bucket, Key=Key)

        fake_s3.delete_object = racing_delete

        with pytest.raises(RuntimeError, match="cleanup_failed"):
            await storage.complete_upload(upload_key)

        assert fake_s3.objects["docs/report.pdf"] == b"%PDF-replacement"

    @pytest.mark.asyncio
    async def test_complete_upload_uses_conditional_delete_during_cleanup(self, fake_s3):
        storage = S3Storage(bucket="bucket", policy=UploadPolicy(max_bytes=16))
        upload = await storage.get_upload_url("docs/report.pdf", "application/pdf")
        upload_key = upload["upload_key"]
        fake_s3.objects[upload_key] = b"%PDF-content"
        fake_s3.object_metadata[upload_key] = {
            "ContentLength": 12,
            "ContentType": "application/pdf",
            "Metadata": {"stackemic-target": "docs/report.pdf"},
        }
        fake_s3.delete_errors[upload_key] = fake_s3.boto_error_type("quarantine delete timeout")
        fake_s3.replace_before_conditional_delete = "docs/report.pdf"

        with pytest.raises(RuntimeError, match="cleanup_failed"):
            await storage.complete_upload(upload_key)

        assert fake_s3.objects["docs/report.pdf"] == b"%PDF-concurrent-replacement"

    @pytest.mark.asyncio
    async def test_cancel_upload_removes_only_quarantined_objects(self, fake_s3):
        storage = S3Storage(bucket="bucket", policy=UploadPolicy(max_bytes=8))
        upload = await storage.get_upload_url("docs/report.pdf", "application/pdf")
        upload_key = upload["upload_key"]
        fake_s3.objects[upload_key] = b"orphan"

        await storage.cancel_upload(upload_key)

        assert upload_key not in fake_s3.objects
        with pytest.raises(ValueError, match="quarantined"):
            await storage.cancel_upload("docs/report.pdf")

    @pytest.mark.asyncio
    async def test_cancel_upload_reports_cleanup_failure(self, fake_s3):
        storage = S3Storage(bucket="bucket", policy=UploadPolicy(max_bytes=8))
        upload = await storage.get_upload_url("docs/report.pdf", "application/pdf")
        upload_key = upload["upload_key"]
        fake_s3.objects[upload_key] = b"orphan"
        fake_s3.delete_error = fake_s3.boto_error_type("delete timeout")

        with pytest.raises(RuntimeError, match="cleanup_failed"):
            await storage.cancel_upload(upload_key)

        assert upload_key in fake_s3.objects

    @pytest.mark.asyncio
    async def test_cleanup_expired_uploads_removes_only_old_quarantine(self, fake_s3):
        storage = S3Storage(bucket="bucket", policy=UploadPolicy(max_bytes=8))
        old_key = ".stackemic-quarantine/old"
        fresh_key = ".stackemic-quarantine/fresh"
        fake_s3.objects[old_key] = b"old"
        fake_s3.objects[fresh_key] = b"fresh"
        fake_s3.objects["published.txt"] = b"published"
        fake_s3.last_modified[old_key] = datetime.now(timezone.utc) - timedelta(days=2)
        fake_s3.last_modified[fresh_key] = datetime.now(timezone.utc)

        removed = await storage.cleanup_expired_uploads(max_age_seconds=86400)

        assert removed == 1
        assert old_key not in fake_s3.objects
        assert fresh_key in fake_s3.objects
        assert "published.txt" in fake_s3.objects
