from __future__ import annotations

import io

import pytest
from stackemic.storage import UploadPolicy
from stackemic.storage.backends.s3 import S3Storage


class _Body:
    def read(self):
        return b"data"


class _Client:
    class exceptions:
        class NoSuchKey(Exception):
            pass

    def upload_fileobj(self, *_args, **_kwargs):
        return None

    def get_object(self, **_kwargs):
        return {"Body": _Body()}

    def delete_object(self, **_kwargs):
        return None

    def head_object(self, **_kwargs):
        return None

    def generate_presigned_url(self, *_args, **_kwargs):
        return "https://example.com"

    def generate_presigned_post(self, *_args, **_kwargs):
        return {"url": "https://example.com", "fields": {}}

    def list_objects_v2(self, **_kwargs):
        return {"Contents": [{"Key": "a"}]}

    def copy_object(self, **_kwargs):
        return None


@pytest.mark.asyncio
async def test_s3_backend_uses_thread_offloading(monkeypatch) -> None:
    calls = {"count": 0}

    async def _run_sync(fn, *args, **kwargs):
        calls["count"] += 1
        return fn(*args, **kwargs)

    monkeypatch.setattr("stackemic.storage.backends.s3.anyio.to_thread.run_sync", _run_sync)

    storage = object.__new__(S3Storage)
    storage.bucket = "b"
    storage.region = "us-east-1"
    storage.endpoint_url = None
    storage.public_url = None
    storage.default_acl = "private"
    storage.policy = UploadPolicy(max_bytes=1024, allow_overwrite=True)
    storage._client = _Client()
    storage._client_error = Exception
    storage._boto_error = Exception

    await storage.save("k", io.BytesIO(b"abc"), "application/octet-stream")
    await storage.get("k")
    await storage.delete("k")
    await storage.exists("k")
    await storage.get_url("k")

    async def _missing(_key):
        return False

    storage.exists = _missing
    await storage.get_upload_url("upload.pdf", "application/pdf")
    await storage.list_files()
    await storage.copy("k", "k2")

    assert calls["count"] >= 8


@pytest.mark.asyncio
async def test_s3_list_files_paginates_until_completion(monkeypatch) -> None:
    pages = [
        {
            "Contents": [{"Key": "a"}, {"Key": "b"}],
            "IsTruncated": True,
            "NextContinuationToken": "page2",
        },
        {
            "Contents": [{"Key": "c"}, {"Key": "d"}],
            "IsTruncated": False,
        },
    ]

    class _PagingClient(_Client):
        def __init__(self) -> None:
            self.calls: list[dict[str, object]] = []
            self._idx = 0

        def list_objects_v2(self, **kwargs):
            self.calls.append(kwargs)
            page = pages[self._idx]
            self._idx += 1
            return page

    storage = object.__new__(S3Storage)
    storage.bucket = "b"
    storage.region = "us-east-1"
    storage.endpoint_url = None
    storage.public_url = None
    storage.default_acl = "private"
    storage.policy = UploadPolicy(max_bytes=1024, allow_overwrite=True)
    storage._client = _PagingClient()
    storage._client_error = Exception
    storage._boto_error = Exception

    result = await storage.list_files(prefix="p/", max_keys=10)
    assert result == ["a", "b", "c", "d"]
    assert len(storage._client.calls) == 2
    assert "ContinuationToken" not in storage._client.calls[0]
    assert storage._client.calls[1]["ContinuationToken"] == "page2"


@pytest.mark.asyncio
async def test_s3_list_files_respects_caller_cap(monkeypatch) -> None:
    class _CapClient(_Client):
        def list_objects_v2(self, **kwargs):
            max_keys = int(kwargs["MaxKeys"])
            return {
                "Contents": [{"Key": f"k{i}"} for i in range(max_keys)],
                "IsTruncated": True,
                "NextContinuationToken": "next",
            }

    storage = object.__new__(S3Storage)
    storage.bucket = "b"
    storage.region = "us-east-1"
    storage.endpoint_url = None
    storage.public_url = None
    storage.default_acl = "private"
    storage.policy = UploadPolicy(max_bytes=1024, allow_overwrite=True)
    storage._client = _CapClient()
    storage._client_error = Exception
    storage._boto_error = Exception

    result = await storage.list_files(prefix="p/", max_keys=3)
    assert result == ["k0", "k1", "k2"]
