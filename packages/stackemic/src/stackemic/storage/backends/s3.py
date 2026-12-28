"""AWS S3 storage backend."""

from __future__ import annotations

import hashlib
from datetime import datetime, timedelta, timezone
from functools import partial
from io import BytesIO
from pathlib import PurePosixPath
from typing import Any, BinaryIO, Dict, Optional, cast
from uuid import uuid4

import anyio

from ..content_validation import (
    CONTENT_SIGNATURE_BYTES,
    ContentValidationError,
    supports_upload_content_validation,
    validate_upload_content,
)
from ..policy import UploadPolicy
from ..upload import UploadFile
from .base import StoredFile


class _StreamingCounter:
    def __init__(
        self,
        source: BinaryIO,
        max_bytes: int,
        chunk_size: int,
    ) -> None:
        self.source = source
        self.chunk_size = max(int(chunk_size), 1)
        self._max_bytes = int(max_bytes)
        self.total = 0
        self._digest = hashlib.sha256()

    def read(self, size: int = -1) -> bytes:
        requested = self.chunk_size if size is None or size < 0 else size
        chunk = self.source.read(requested)
        if not chunk:
            return b""
        self.total += len(chunk)
        if self.total > self._max_bytes:
            raise ValueError(f"File too large: {self.total} bytes (max: {self._max_bytes})")
        self._digest.update(chunk)
        return cast(bytes, chunk)

    def rewind(self) -> None:
        if hasattr(self.source, "seek"):
            self.source.seek(0)

    @property
    def hexdigest(self) -> str:
        return self._digest.hexdigest()


class _PrefixedBody:
    def __init__(self, prefix: bytes, source: BinaryIO) -> None:
        self._prefix = BytesIO(prefix)
        self._source = source

    def read(self, size: int = -1) -> bytes:
        if size is None or size < 0:
            return self._prefix.read() + self._source.read()
        prefix = self._prefix.read(size)
        if len(prefix) == size:
            return prefix
        return prefix + self._source.read(size - len(prefix))


class S3Storage:
    """AWS S3 storage backend."""

    _QUARANTINE_PREFIX = ".stackemic-quarantine/"

    def __init__(
        self,
        bucket: str,
        region: str = "us-east-1",
        *,
        access_key: Optional[str] = None,
        secret_key: Optional[str] = None,
        endpoint_url: Optional[str] = None,
        public_url: Optional[str] = None,
        default_acl: str = "private",
        policy: UploadPolicy,
        connect_timeout: float = 5.0,
        read_timeout: float = 30.0,
        max_attempts: int = 3,
    ) -> None:
        try:
            import boto3  # type: ignore[import-not-found]
            from botocore.config import Config  # type: ignore[import-not-found]
            from botocore.exceptions import (  # type: ignore[import-not-found]
                BotoCoreError,
                ClientError,
            )
        except ImportError:
            raise ImportError("boto3 is required for S3 storage. Install with: pip install boto3")

        self.bucket = bucket
        self.region = region
        self.endpoint_url = endpoint_url
        self.public_url = public_url
        self.default_acl = default_acl
        self.policy = policy

        if connect_timeout <= 0 or read_timeout <= 0:
            raise ValueError("S3 client timeouts must be positive")
        if max_attempts < 1:
            raise ValueError("S3 client max_attempts must be at least 1")

        client_kwargs: dict[str, object] = {
            "region_name": region,
            "config": Config(
                connect_timeout=float(connect_timeout),
                read_timeout=float(read_timeout),
                retries={"mode": "standard", "total_max_attempts": max_attempts},
            ),
        }
        if endpoint_url:
            client_kwargs["endpoint_url"] = endpoint_url
        if access_key and secret_key:
            client_kwargs["aws_access_key_id"] = access_key
            client_kwargs["aws_secret_access_key"] = secret_key

        self._client = boto3.client("s3", **client_kwargs)
        self._client_error = ClientError
        self._boto_error = BotoCoreError

    async def save(
        self,
        key: str,
        data: BinaryIO,
        content_type: str = "application/octet-stream",
        *,
        acl: Optional[str] = None,
        metadata: Optional[Dict[str, str]] = None,
    ) -> StoredFile:
        """Store an object.

        Protected writes use one conditional PutObject request. Managed multipart
        uploads remain available only when overwrite is allowed because boto3's
        upload_fileobj does not forward conditional-write parameters. Protected
        writes therefore have S3's 5 GiB single-object PUT limit.
        """
        self._validate_public_key(key)

        wrapper = _StreamingCounter(data, self.policy.max_bytes, self.policy.chunk_size)
        wrapper.rewind()

        extra_args: dict[str, object] = {"ContentType": content_type}
        if acl or self.default_acl:
            extra_args["ACL"] = acl or self.default_acl
        if metadata:
            extra_args["Metadata"] = metadata

        try:
            if self.policy.allow_overwrite:
                await anyio.to_thread.run_sync(
                    lambda: self._client.upload_fileobj(
                        wrapper,
                        self.bucket,
                        key,
                        ExtraArgs=extra_args,
                    )
                )
            else:
                await anyio.to_thread.run_sync(
                    lambda: self._client.put_object(
                        Bucket=self.bucket,
                        Key=key,
                        Body=wrapper,
                        IfNoneMatch="*",
                        **extra_args,
                    )
                )
        except self._client_error as exc:
            error_code = self._client_error_code(exc)
            if error_code in {"PreconditionFailed", "412"}:
                raise ValueError(f"File already exists and overwrite is disabled: {key}") from exc
            if error_code in {"ConditionalRequestConflict", "409"}:
                raise RuntimeError(f"s3_save_conflict:{key}") from exc
            raise RuntimeError(f"s3_save_failed:{key}") from exc
        except self._boto_error as exc:
            raise RuntimeError(f"s3_save_failed:{key}") from exc

        url: Optional[str]
        if self.public_url:
            url = f"{self.public_url.rstrip('/')}/{key}"
        elif self.default_acl == "public-read":
            if self.endpoint_url:
                url = f"{self.endpoint_url}/{self.bucket}/{key}"
            else:
                url = f"https://{self.bucket}.s3.{self.region}.amazonaws.com/{key}"
        else:
            url = await self.get_url(key)

        return StoredFile(
            key=key,
            size=wrapper.total,
            content_type=content_type,
            url=url,
            etag=wrapper.hexdigest,
            metadata=metadata or {},
        )

    async def get(self, key: str) -> Optional[bytes]:
        self._validate_public_key(key)
        try:
            response = await anyio.to_thread.run_sync(
                lambda: self._client.get_object(Bucket=self.bucket, Key=key)
            )
            return cast(bytes, await anyio.to_thread.run_sync(response["Body"].read))
        except self._client.exceptions.NoSuchKey:
            return None
        except self._client_error as exc:
            if self._is_not_found_code(self._client_error_code(exc)):
                return None
            raise RuntimeError(f"s3_get_failed:{key}") from exc
        except self._boto_error as exc:
            raise RuntimeError(f"s3_get_failed:{key}") from exc

    async def delete(self, key: str) -> bool:
        self._validate_public_key(key)
        try:
            await anyio.to_thread.run_sync(
                lambda: self._client.delete_object(Bucket=self.bucket, Key=key)
            )
            return True
        except self._client_error as exc:
            raise RuntimeError(f"s3_delete_failed:{key}") from exc
        except self._boto_error as exc:
            raise RuntimeError(f"s3_delete_failed:{key}") from exc

    async def exists(self, key: str) -> bool:
        self._validate_public_key(key)
        try:
            await anyio.to_thread.run_sync(
                lambda: self._client.head_object(Bucket=self.bucket, Key=key)
            )
            return True
        except self._client_error as exc:
            if self._is_not_found_code(self._client_error_code(exc)):
                return False
            raise RuntimeError(f"s3_exists_failed:{key}") from exc
        except self._boto_error as exc:
            raise RuntimeError(f"s3_exists_failed:{key}") from exc

    async def get_url(
        self,
        key: str,
        expires: int = 3600,
        *,
        response_content_type: Optional[str] = None,
        response_content_disposition: Optional[str] = None,
    ) -> Optional[str]:
        self._validate_public_key(key)
        try:
            params = {
                "Bucket": self.bucket,
                "Key": key,
            }
            if response_content_type:
                params["ResponseContentType"] = response_content_type
            if response_content_disposition:
                params["ResponseContentDisposition"] = response_content_disposition

            return cast(
                str,
                await anyio.to_thread.run_sync(
                    lambda: self._client.generate_presigned_url(
                        "get_object",
                        Params=params,
                        ExpiresIn=expires,
                    )
                ),
            )
        except self._client_error as exc:
            raise RuntimeError(f"s3_get_url_failed:{key}") from exc
        except self._boto_error as exc:
            raise RuntimeError(f"s3_get_url_failed:{key}") from exc

    async def get_upload_url(
        self,
        key: str,
        content_type: str = "application/octet-stream",
        expires: int = 3600,
    ) -> dict[str, object]:
        self._validate_upload_request(key, content_type)
        if await self.exists(key):
            raise ValueError(f"File already exists and overwrite is disabled: {key}")

        upload_key = f"{self._QUARANTINE_PREFIX}{uuid4().hex}"
        target_metadata = {"stackemic-target": key}
        fields = {
            "key": upload_key,
            "Content-Type": content_type,
            "acl": "private",
            "x-amz-meta-stackemic-target": key,
        }
        conditions: list[object] = [
            {"key": upload_key},
            {"Content-Type": content_type},
            {"acl": "private"},
            {"x-amz-meta-stackemic-target": key},
            ["content-length-range", 1, self.policy.max_bytes],
        ]
        try:
            response = await anyio.to_thread.run_sync(
                lambda: self._client.generate_presigned_post(
                    self.bucket,
                    upload_key,
                    Fields=fields,
                    Conditions=conditions,
                    ExpiresIn=expires,
                )
            )
            return {
                "url": response["url"],
                "fields": response["fields"],
                "upload_key": upload_key,
                "target_key": key,
                "expires_in": expires,
                "metadata": target_metadata,
            }
        except self._client_error as exc:
            raise RuntimeError(f"s3_get_upload_url_failed:{key}") from exc
        except self._boto_error as exc:
            raise RuntimeError(f"s3_get_upload_url_failed:{key}") from exc

    async def complete_upload(self, upload_key: str) -> StoredFile:
        """Verify a quarantined direct upload before publishing it."""
        self._validate_quarantine_key(upload_key)
        published_key: str | None = None
        target_key: str | None = None
        publication_attempted = False
        source_body: Any | None = None
        try:
            head = await anyio.to_thread.run_sync(
                lambda: self._client.head_object(Bucket=self.bucket, Key=upload_key)
            )
            metadata = head.get("Metadata", {})
            target_key = str(metadata.get("stackemic-target", ""))
            content_type = str(head.get("ContentType", ""))
            size = int(head.get("ContentLength", -1))

            self._validate_upload_request(target_key, content_type)
            if size < 1 or size > self.policy.max_bytes:
                raise ValueError(f"File too large: {size} bytes (max: {self.policy.max_bytes})")
            if await self.exists(target_key):
                raise ValueError(f"File already exists and overwrite is disabled: {target_key}")

            etag = str(head.get("ETag", "")).strip('"')
            get_params = {"Bucket": self.bucket, "Key": upload_key}
            if etag:
                get_params["IfMatch"] = etag
            source = await anyio.to_thread.run_sync(lambda: self._client.get_object(**get_params))
            source_body = source["Body"]
            prefix = await anyio.to_thread.run_sync(
                lambda: source_body.read(CONTENT_SIGNATURE_BYTES)
            )
            if supports_upload_content_validation(target_key):
                try:
                    validate_upload_content(
                        UploadFile(
                            filename=target_key,
                            content_type=content_type,
                            file=BytesIO(prefix),
                        )
                    )
                except ContentValidationError as exc:
                    raise ValueError(f"Invalid upload content: {exc}") from exc
            published_metadata = {
                str(name): str(value)
                for name, value in metadata.items()
                if name != "stackemic-target"
            }
            publication_metadata = {
                **published_metadata,
                "stackemic-upload": upload_key,
            }
            try:
                publication_attempted = True
                await anyio.to_thread.run_sync(
                    lambda: self._client.put_object(
                        Bucket=self.bucket,
                        Key=target_key,
                        Body=_PrefixedBody(prefix, source_body),
                        ContentLength=size,
                        ContentType=content_type,
                        ACL=self.default_acl,
                        Metadata=publication_metadata,
                        IfNoneMatch="*",
                    )
                )
            except self._client_error as exc:
                if self._client_error_code(exc).strip().lower() in {
                    "412",
                    "conditionalrequestconflict",
                    "preconditionfailed",
                }:
                    raise ValueError(
                        f"File already exists and overwrite is disabled: {target_key}"
                    ) from exc
                raise
            published_key = target_key
            await self._cleanup_upload(upload_key, required=True)
            return StoredFile(
                key=target_key,
                size=size,
                content_type=content_type,
                url=await self._stored_url(target_key),
                etag=etag or None,
                metadata=published_metadata,
            )
        except (self._client_error, self._boto_error) as exc:
            with anyio.CancelScope(shield=True):
                if published_key is not None:
                    await self._cleanup_publication_if_owned(
                        published_key,
                        upload_key,
                        required=True,
                    )
                elif publication_attempted and target_key is not None:
                    await self._cleanup_publication_if_owned(
                        target_key,
                        upload_key,
                        required=True,
                    )
                await self._cleanup_upload(upload_key, required=True)
            raise RuntimeError(f"s3_complete_upload_failed:{upload_key}") from exc
        except Exception:
            with anyio.CancelScope(shield=True):
                if published_key is not None:
                    await self._cleanup_publication_if_owned(
                        published_key,
                        upload_key,
                        required=True,
                    )
                elif publication_attempted and target_key is not None:
                    await self._cleanup_publication_if_owned(
                        target_key,
                        upload_key,
                        required=True,
                    )
                await self._cleanup_upload(upload_key, required=True)
            raise
        except BaseException:
            with anyio.CancelScope(shield=True):
                if published_key is not None:
                    await self._cleanup_publication_if_owned(published_key, upload_key)
                elif publication_attempted and target_key is not None:
                    await self._cleanup_publication_if_owned(target_key, upload_key)
                await self._cleanup_upload(upload_key)
            raise
        finally:
            if source_body is not None:
                with anyio.CancelScope(shield=True):
                    try:
                        await anyio.to_thread.run_sync(source_body.close)
                    except Exception:
                        pass

    async def cancel_upload(self, upload_key: str) -> None:
        """Remove an abandoned quarantined upload."""
        self._validate_quarantine_key(upload_key)
        await self._cleanup_upload(upload_key, required=True)

    async def cleanup_expired_uploads(
        self,
        *,
        max_age_seconds: int = 86400,
        max_keys: int = 1000,
    ) -> int:
        """Delete a bounded batch of abandoned quarantine objects."""
        if max_age_seconds < 1 or max_keys < 1:
            raise ValueError("Quarantine cleanup bounds must be positive")
        cutoff = datetime.now(timezone.utc) - timedelta(seconds=max_age_seconds)
        try:
            response = await anyio.to_thread.run_sync(
                lambda: self._client.list_objects_v2(
                    Bucket=self.bucket,
                    Prefix=self._QUARANTINE_PREFIX,
                    MaxKeys=max_keys,
                )
            )
            removed = 0
            for item in response.get("Contents", ()):
                key = item.get("Key")
                modified = item.get("LastModified")
                if not isinstance(key, str) or not isinstance(modified, datetime):
                    continue
                if modified.tzinfo is None:
                    modified = modified.replace(tzinfo=timezone.utc)
                if modified > cutoff:
                    continue
                await anyio.to_thread.run_sync(
                    partial(
                        self._client.delete_object,
                        Bucket=self.bucket,
                        Key=key,
                    )
                )
                removed += 1
            return removed
        except (self._client_error, self._boto_error) as exc:
            raise RuntimeError("s3_quarantine_cleanup_failed") from exc

    def _validate_upload_request(self, key: str, content_type: str) -> None:
        normalized_key = key.strip()
        if key != normalized_key:
            raise ValueError("Direct upload keys must use canonical surrounding whitespace")
        if not normalized_key or normalized_key.startswith(self._QUARANTINE_PREFIX):
            raise ValueError("A valid non-quarantine upload key is required")
        if self.policy.allowed_types and content_type not in self.policy.allowed_types:
            raise ValueError(f"Content type is not allowed: {content_type}")
        if self.policy.allowed_extensions:
            extension = PurePosixPath(normalized_key).suffix.lower().lstrip(".")
            allowed = {item.lower().lstrip(".") for item in self.policy.allowed_extensions}
            if extension not in allowed:
                raise ValueError(f"File extension is not allowed: {extension or '<none>'}")
        if not supports_upload_content_validation(normalized_key):
            raise ValueError("Direct uploads require a format with registered content validation")

    def _validate_quarantine_key(self, upload_key: str) -> None:
        token = upload_key.removeprefix(self._QUARANTINE_PREFIX)
        if not upload_key.startswith(self._QUARANTINE_PREFIX) or not token or "/" in token:
            raise ValueError("Invalid quarantined upload key")

    def _validate_public_key(self, key: str) -> None:
        if key.startswith(self._QUARANTINE_PREFIX):
            raise ValueError("Quarantine object keys are internal")

    async def _stored_url(self, key: str) -> Optional[str]:
        if self.public_url:
            return f"{self.public_url.rstrip('/')}/{key}"
        if self.default_acl == "public-read":
            if self.endpoint_url:
                return f"{self.endpoint_url}/{self.bucket}/{key}"
            return f"https://{self.bucket}.s3.{self.region}.amazonaws.com/{key}"
        return await self.get_url(key)

    async def _cleanup_upload(
        self,
        upload_key: str,
        *,
        required: bool = False,
    ) -> bool:
        return await self._cleanup_object(upload_key, required=required)

    async def _cleanup_object(self, key: str, *, required: bool = False) -> bool:
        try:
            await anyio.to_thread.run_sync(
                lambda: self._client.delete_object(Bucket=self.bucket, Key=key)
            )
            return True
        except Exception as exc:
            if required:
                raise RuntimeError(f"s3_upload_cleanup_failed:{key}") from exc
            return False

    async def _cleanup_publication_if_owned(
        self,
        target_key: str,
        upload_key: str,
        *,
        required: bool = False,
    ) -> bool:
        try:
            head = await anyio.to_thread.run_sync(
                lambda: self._client.head_object(Bucket=self.bucket, Key=target_key)
            )
        except self._client_error as exc:
            if self._client_error_code(exc).strip().lower() in {
                "404",
                "notfound",
                "nosuchkey",
            }:
                return True
            if required:
                raise RuntimeError(f"s3_upload_cleanup_failed:{target_key}") from exc
            return False
        except Exception as exc:
            if required:
                raise RuntimeError(f"s3_upload_cleanup_failed:{target_key}") from exc
            return False
        metadata = head.get("Metadata", {})
        if metadata.get("stackemic-upload") == upload_key:
            etag = str(head.get("ETag", ""))
            if not etag:
                if required:
                    raise RuntimeError(f"s3_upload_cleanup_failed:{target_key}")
                return False
            try:
                await anyio.to_thread.run_sync(
                    partial(
                        self._client.delete_object,
                        Bucket=self.bucket,
                        Key=target_key,
                        IfMatch=etag,
                    )
                )
                return True
            except self._client_error as exc:
                if self._client_error_code(exc).strip().lower() in {
                    "412",
                    "conditionalrequestconflict",
                    "preconditionfailed",
                }:
                    return True
                if required:
                    raise RuntimeError(f"s3_upload_cleanup_failed:{target_key}") from exc
                return False
            except Exception as exc:
                if required:
                    raise RuntimeError(f"s3_upload_cleanup_failed:{target_key}") from exc
                return False
        return True

    async def list_files(
        self,
        prefix: str = "",
        *,
        max_keys: int = 1000,
    ) -> list:
        self._validate_public_key(prefix)
        try:
            keys: list[str] = []
            scanned = 0
            scan_limit = max_keys * 2
            continuation_token: str | None = None

            while len(keys) < max_keys and scanned < scan_limit:
                remaining_results = max_keys - len(keys)
                remaining_scan = scan_limit - scanned
                request_max = min(remaining_results, remaining_scan)

                def _list_page() -> dict[str, Any]:
                    params: dict[str, Any] = {
                        "Bucket": self.bucket,
                        "Prefix": prefix,
                        "MaxKeys": request_max,
                    }
                    if continuation_token:
                        params["ContinuationToken"] = continuation_token
                    return cast(dict[str, Any], self._client.list_objects_v2(**params))

                response = await anyio.to_thread.run_sync(_list_page)
                contents = list(response.get("Contents", []))
                scanned += len(contents)
                keys.extend(
                    str(obj["Key"])
                    for obj in contents
                    if not str(obj["Key"]).startswith(self._QUARANTINE_PREFIX)
                )
                if not bool(response.get("IsTruncated")):
                    break
                continuation_token = cast(str | None, response.get("NextContinuationToken"))
                if not continuation_token:
                    break

            return keys[:max_keys]
        except self._client_error as exc:
            raise RuntimeError(f"s3_list_failed:{prefix}") from exc
        except self._boto_error as exc:
            raise RuntimeError(f"s3_list_failed:{prefix}") from exc

    async def copy(
        self,
        source_key: str,
        dest_key: str,
    ) -> bool:
        self._validate_public_key(source_key)
        self._validate_public_key(dest_key)
        try:
            await anyio.to_thread.run_sync(
                lambda: self._client.copy_object(
                    Bucket=self.bucket,
                    CopySource={"Bucket": self.bucket, "Key": source_key},
                    Key=dest_key,
                )
            )
            return True
        except self._client_error as exc:
            raise RuntimeError(f"s3_copy_failed:{source_key}->{dest_key}") from exc
        except self._boto_error as exc:
            raise RuntimeError(f"s3_copy_failed:{source_key}->{dest_key}") from exc

    def _client_error_code(self, exc: Exception) -> str:
        response = getattr(exc, "response", None)
        if not isinstance(response, dict):
            return ""
        error = response.get("Error", {})
        if not isinstance(error, dict):
            return ""
        code = error.get("Code", "")
        return str(code or "").strip()

    def _is_not_found_code(self, code: str) -> bool:
        normalized = code.strip().lower()
        return normalized in {"404", "nosuchkey", "notfound"}


__all__ = ["S3Storage"]
