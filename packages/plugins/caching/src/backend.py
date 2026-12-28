"""Cache backend contracts and built-in implementations."""

from __future__ import annotations

import json
import math
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any, Generic, List, Optional, Protocol, Set, TypeVar, runtime_checkable

T = TypeVar("T")

_REDIS_CACHE_CODEC = "stackemic.redis-cache-entry"
_REDIS_CACHE_CODEC_VERSION = 1
_DEFAULT_MAX_REDIS_ENTRY_BYTES = 8 * 1024 * 1024
_MAX_JSON_DEPTH = 64


class _InvalidCachePayload(ValueError):
    """Raised when persisted cache data does not satisfy the trusted codec schema."""


def _validate_json_value(value: Any, *, depth: int = 0) -> None:
    if depth > _MAX_JSON_DEPTH:
        raise TypeError(f"Cache values may not exceed {_MAX_JSON_DEPTH} nested containers.")
    if value is None or isinstance(value, (bool, str, int)):
        return
    if isinstance(value, float):
        if not math.isfinite(value):
            raise TypeError("Cache values may not contain non-finite floats.")
        return
    if isinstance(value, list):
        for item in value:
            _validate_json_value(item, depth=depth + 1)
        return
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str):
                raise TypeError("Cache object keys must be strings.")
            _validate_json_value(item, depth=depth + 1)
        return
    raise TypeError(
        "RedisCache values must contain only JSON-compatible primitives, lists, and objects."
    )


def _encode_cache_entry(entry: CacheEntry[Any], *, max_entry_bytes: int) -> bytes:
    if not isinstance(entry, CacheEntry):
        raise TypeError("RedisCache.set() requires a CacheEntry value.")
    if isinstance(entry.created_at, bool) or not isinstance(entry.created_at, (int, float)):
        raise TypeError("CacheEntry.created_at must be a finite number.")
    try:
        created_at = float(entry.created_at)
    except OverflowError as exc:
        raise TypeError("CacheEntry.created_at must be a finite number.") from exc
    if not math.isfinite(created_at):
        raise TypeError("CacheEntry.created_at must be a finite number.")

    ttl: float | None = None
    if entry.ttl is not None:
        if isinstance(entry.ttl, bool) or not isinstance(entry.ttl, (int, float)):
            raise TypeError("CacheEntry.ttl must be a finite number or None.")
        try:
            ttl = float(entry.ttl)
        except OverflowError as exc:
            raise TypeError("CacheEntry.ttl must be a finite number or None.") from exc
        if not math.isfinite(ttl):
            raise TypeError("CacheEntry.ttl must be a finite number or None.")

    if not isinstance(entry.tags, set) or any(not isinstance(tag, str) for tag in entry.tags):
        raise TypeError("CacheEntry.tags must be a set of strings.")
    _validate_json_value(entry.value)

    payload = {
        "codec": _REDIS_CACHE_CODEC,
        "version": _REDIS_CACHE_CODEC_VERSION,
        "entry": {
            "value": entry.value,
            "created_at": created_at,
            "ttl": ttl,
            "tags": sorted(entry.tags),
        },
    }
    encoded = json.dumps(
        payload,
        allow_nan=False,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    if len(encoded) > max_entry_bytes:
        raise ValueError(f"Serialized cache entry exceeds maximum size of {max_entry_bytes} bytes.")
    return encoded


def _reject_duplicate_json_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise _InvalidCachePayload(f"Duplicate JSON object key: {key}")
        result[key] = value
    return result


def _reject_json_constant(value: str) -> None:
    raise _InvalidCachePayload(f"Non-finite JSON number: {value}")


def _decode_cache_entry(raw: Any, *, max_entry_bytes: int) -> CacheEntry[Any]:
    try:
        if isinstance(raw, str):
            if len(raw) > max_entry_bytes:
                raise _InvalidCachePayload("Cache payload exceeds maximum size.")
            payload_bytes = raw.encode("utf-8")
        elif isinstance(raw, (bytes, bytearray, memoryview)):
            payload_bytes = bytes(raw)
        else:
            raise _InvalidCachePayload("Cache payload must be bytes or text.")

        if len(payload_bytes) > max_entry_bytes:
            raise _InvalidCachePayload("Cache payload exceeds maximum size.")
        decoded = json.loads(
            payload_bytes.decode("utf-8"),
            object_pairs_hook=_reject_duplicate_json_keys,
            parse_constant=_reject_json_constant,
        )
    except _InvalidCachePayload:
        raise
    except (json.JSONDecodeError, TypeError, UnicodeError, ValueError, RecursionError) as exc:
        raise _InvalidCachePayload("Cache payload is not valid JSON.") from exc

    if not isinstance(decoded, dict) or set(decoded) != {"codec", "version", "entry"}:
        raise _InvalidCachePayload("Cache payload envelope is invalid.")
    if decoded["codec"] != _REDIS_CACHE_CODEC:
        raise _InvalidCachePayload("Cache payload codec is unsupported.")
    if (
        isinstance(decoded["version"], bool)
        or not isinstance(decoded["version"], int)
        or decoded["version"] != _REDIS_CACHE_CODEC_VERSION
    ):
        raise _InvalidCachePayload("Cache payload version is unsupported.")

    entry_data = decoded["entry"]
    if not isinstance(entry_data, dict) or set(entry_data) != {
        "value",
        "created_at",
        "ttl",
        "tags",
    }:
        raise _InvalidCachePayload("Cache entry schema is invalid.")

    created_at = entry_data["created_at"]
    if isinstance(created_at, bool) or not isinstance(created_at, (int, float)):
        raise _InvalidCachePayload("Cache entry created_at is invalid.")
    try:
        created_at = float(created_at)
    except OverflowError as exc:
        raise _InvalidCachePayload("Cache entry created_at is invalid.") from exc
    if not math.isfinite(created_at):
        raise _InvalidCachePayload("Cache entry created_at is invalid.")

    ttl = entry_data["ttl"]
    if ttl is not None:
        if isinstance(ttl, bool) or not isinstance(ttl, (int, float)):
            raise _InvalidCachePayload("Cache entry ttl is invalid.")
        try:
            ttl = float(ttl)
        except OverflowError as exc:
            raise _InvalidCachePayload("Cache entry ttl is invalid.") from exc
        if not math.isfinite(ttl):
            raise _InvalidCachePayload("Cache entry ttl is invalid.")

    tags = entry_data["tags"]
    if (
        not isinstance(tags, list)
        or any(not isinstance(tag, str) for tag in tags)
        or len(tags) != len(set(tags))
    ):
        raise _InvalidCachePayload("Cache entry tags are invalid.")
    try:
        _validate_json_value(entry_data["value"])
    except TypeError as exc:
        raise _InvalidCachePayload("Cache entry value is invalid.") from exc

    return CacheEntry(
        value=entry_data["value"],
        created_at=created_at,
        ttl=ttl,
        tags=set(tags),
    )


@dataclass()
class CacheEntry(Generic[T]):
    """A cached value with expiry and invalidation metadata."""

    value: T
    created_at: float
    ttl: Optional[float] = None
    tags: Set[str] = field(default_factory=set)

    @property
    def expires_at(self) -> Optional[float]:
        if self.ttl is None:
            return None
        return self.created_at + self.ttl

    def is_expired(self, now: Optional[float] = None) -> bool:
        if self.ttl is None:
            return False
        if now is None:
            now = time.time()
        return now >= self.created_at + self.ttl


@runtime_checkable
class CacheBackend(Protocol):
    """Backend protocol for cache storage implementations."""

    def get(self, key: str) -> Optional[CacheEntry[Any]]:
        """Retrieve a cache entry by key."""
        ...

    def set(self, key: str, entry: CacheEntry[Any]) -> None:
        """Store a cache entry."""
        ...

    def delete(self, key: str) -> bool:
        """Delete a cache entry. Returns True if deleted."""
        ...

    def clear(self) -> None:
        """Clear all cache entries."""
        ...

    def invalidate_tags(self, tags: Set[str]) -> int:
        """Invalidate all entries with any of the given tags."""
        ...


class InMemoryCache:
    """Thread-safe in-memory cache backend with TTL and LRU eviction."""

    # A worker process uses the cache of the main process through these members.
    __stackemic_worker_methods__ = (
        "get",
        "set",
        "delete",
        "clear",
        "invalidate_tags",
        "size",
        "keys",
        "cleanup_expired",
    )
    __stackemic_worker_attributes__ = ("backend_name",)

    @property
    def backend_name(self) -> str:
        return type(self).__name__

    def __init__(
        self,
        *,
        default_ttl: Optional[float] = None,
        max_size: Optional[int] = None,
    ) -> None:
        self._data: dict[str, CacheEntry[Any]] = {}
        self._access_order: OrderedDict[str, None] = OrderedDict()
        self._tags_to_keys: dict[str, Set[str]] = {}
        self._lock = threading.Lock()
        self._default_ttl = default_ttl
        self._max_size = max_size

    def get(self, key: str) -> Optional[CacheEntry[Any]]:
        with self._lock:
            entry = self._data.get(key)
            if entry is None:
                return None
            if entry.is_expired():
                self._delete_internal(key)
                return None
            self._access_order.move_to_end(key)
            return entry

    def set(self, key: str, entry: CacheEntry[Any]) -> None:
        with self._lock:
            if entry.ttl is None and self._default_ttl is not None:
                entry = CacheEntry(
                    value=entry.value,
                    created_at=entry.created_at,
                    ttl=self._default_ttl,
                    tags=entry.tags,
                )

            if self._max_size is not None:
                while len(self._data) >= self._max_size and self._access_order:
                    oldest_key = next(iter(self._access_order))
                    if oldest_key == key:
                        break
                    self._delete_internal(oldest_key)

            if key in self._data:
                self._delete_internal(key)

            self._data[key] = entry
            for tag in entry.tags:
                self._tags_to_keys.setdefault(tag, set()).add(key)
            self._access_order[key] = None

    def delete(self, key: str) -> bool:
        with self._lock:
            return self._delete_internal(key)

    def clear(self) -> None:
        with self._lock:
            self._data.clear()
            self._access_order.clear()
            self._tags_to_keys.clear()

    def invalidate_tags(self, tags: Set[str]) -> int:
        with self._lock:
            keys_to_delete: Set[str] = set()
            for tag in tags:
                keys_to_delete.update(self._tags_to_keys.get(tag, set()))

            count = 0
            for key in keys_to_delete:
                if self._delete_internal(key):
                    count += 1
            return count

    def size(self) -> int:
        with self._lock:
            return len(self._data)

    def keys(self) -> List[str]:
        with self._lock:
            return list(self._data.keys())

    def cleanup_expired(self) -> int:
        with self._lock:
            now = time.time()
            expired_keys = [key for key, entry in self._data.items() if entry.is_expired(now)]
            count = 0
            for key in expired_keys:
                if self._delete_internal(key):
                    count += 1
            return count

    def _delete_internal(self, key: str) -> bool:
        if key not in self._data:
            return False

        entry = self._data.pop(key)
        for tag in entry.tags:
            keys = self._tags_to_keys.get(tag)
            if keys is None:
                continue
            keys.discard(key)
            if not keys:
                del self._tags_to_keys[tag]
        self._access_order.pop(key, None)
        return True


_REDIS_SET_SCRIPT = """
-- stackemic:set:v1
local logical_key = ARGV[1]
local payload = ARGV[2]
local ttl = tonumber(ARGV[3])
local old_tag_keys = redis.call('SMEMBERS', KEYS[2])
if #old_tag_keys == 0 then
    local old_payload = redis.call('GET', KEYS[1])
    if old_payload then
        local decoded, envelope = pcall(cjson.decode, old_payload)
        if decoded and type(envelope) == 'table' and type(envelope.entry) == 'table' and type(envelope.entry.tags) == 'table' then
            for _, tag in ipairs(envelope.entry.tags) do
                table.insert(old_tag_keys, ARGV[4] .. tag)
            end
        end
    end
end
for _, tag_key in ipairs(old_tag_keys) do
    redis.call('SREM', tag_key, logical_key)
end
redis.call('UNLINK', KEYS[2])
if ttl > 0 then
    redis.call('SET', KEYS[1], payload, 'EX', ttl)
else
    redis.call('SET', KEYS[1], payload)
end
for index = 3, #KEYS do
    redis.call('SADD', KEYS[index], logical_key)
    redis.call('SADD', KEYS[2], KEYS[index])
end
return 1
"""

_REDIS_DELETE_SCRIPT = """
-- stackemic:delete:v1
local logical_key = ARGV[1]
local tag_keys = redis.call('SMEMBERS', KEYS[2])
if #tag_keys == 0 then
    local payload = redis.call('GET', KEYS[1])
    if payload then
        local decoded, envelope = pcall(cjson.decode, payload)
        if decoded and type(envelope) == 'table' and type(envelope.entry) == 'table' and type(envelope.entry.tags) == 'table' then
            for _, tag in ipairs(envelope.entry.tags) do
                table.insert(tag_keys, ARGV[2] .. tag)
            end
        end
    end
end
for _, tag_key in ipairs(tag_keys) do
    redis.call('SREM', tag_key, logical_key)
end
redis.call('UNLINK', KEYS[2])
return redis.call('UNLINK', KEYS[1])
"""

_REDIS_INVALIDATE_TAGS_SCRIPT = """
-- stackemic:invalidate-tags:v1
local entry_prefix = ARGV[1]
local reverse_prefix = ARGV[2]
local tag_prefix = ARGV[3]
local logical_keys = {}
for _, tag_key in ipairs(KEYS) do
    for _, logical_key in ipairs(redis.call('SMEMBERS', tag_key)) do
        logical_keys[logical_key] = true
    end
end
local deleted = 0
for logical_key, _ in pairs(logical_keys) do
    local reverse_key = reverse_prefix .. logical_key
    local tag_keys = redis.call('SMEMBERS', reverse_key)
    if #tag_keys == 0 then
        local payload = redis.call('GET', entry_prefix .. logical_key)
        if payload then
            local decoded, envelope = pcall(cjson.decode, payload)
            if decoded and type(envelope) == 'table' and type(envelope.entry) == 'table' and type(envelope.entry.tags) == 'table' then
                for _, tag in ipairs(envelope.entry.tags) do
                    table.insert(tag_keys, tag_prefix .. tag)
                end
            end
        end
    end
    for _, tag_key in ipairs(tag_keys) do
        redis.call('SREM', tag_key, logical_key)
    end
    redis.call('UNLINK', reverse_key)
    deleted = deleted + redis.call('UNLINK', entry_prefix .. logical_key)
end
for _, tag_key in ipairs(KEYS) do
    redis.call('UNLINK', tag_key)
end
return deleted
"""


class RedisCache:
    """Redis cache backend using a caller-provided redis-py client."""

    def __init__(
        self,
        client: Any,
        *,
        namespace: str = "stackemic",
        max_entry_bytes: int = _DEFAULT_MAX_REDIS_ENTRY_BYTES,
    ) -> None:
        if isinstance(max_entry_bytes, bool) or not isinstance(max_entry_bytes, int):
            raise TypeError("max_entry_bytes must be a positive integer.")
        if max_entry_bytes <= 0:
            raise ValueError("max_entry_bytes must be a positive integer.")
        self._client = client
        self._namespace = namespace.strip(":") or "stackemic"
        self._max_entry_bytes = max_entry_bytes

    def get(self, key: str) -> Optional[CacheEntry[Any]]:
        entry = self._load_entry(key)
        if entry is None:
            return None
        if entry.is_expired():
            self.delete(key)
            return None
        return entry

    def set(self, key: str, entry: CacheEntry[Any]) -> None:
        payload = _encode_cache_entry(entry, max_entry_bytes=self._max_entry_bytes)
        ttl = max(1, int(entry.ttl)) if entry.ttl is not None else 0
        tag_keys = [self._tag_key(tag) for tag in sorted(entry.tags)]
        redis_keys = [self._entry_key(key), self._entry_tags_key(key), *tag_keys]
        self._client.eval(
            _REDIS_SET_SCRIPT,
            len(redis_keys),
            *redis_keys,
            key,
            payload,
            ttl,
            f"{self._namespace}:tag:",
        )

    def delete(self, key: str) -> bool:
        return bool(
            self._client.eval(
                _REDIS_DELETE_SCRIPT,
                2,
                self._entry_key(key),
                self._entry_tags_key(key),
                key,
                f"{self._namespace}:tag:",
            )
        )

    def clear(self) -> None:
        batch: list[Any] = []
        unlink = getattr(self._client, "unlink", None)
        delete = unlink if callable(unlink) else self._client.delete
        for key in self._client.scan_iter(match=f"{self._namespace}:*"):
            batch.append(key)
            if len(batch) >= 1_000:
                delete(*batch)
                batch.clear()
        if batch:
            delete(*batch)

    def invalidate_tags(self, tags: Set[str]) -> int:
        tag_keys = [self._tag_key(tag) for tag in sorted(tags)]
        if not tag_keys:
            return 0
        return int(
            self._client.eval(
                _REDIS_INVALIDATE_TAGS_SCRIPT,
                len(tag_keys),
                *tag_keys,
                f"{self._namespace}:entry:",
                f"{self._namespace}:entry-tags:",
                f"{self._namespace}:tag:",
            )
        )

    def get_without_expiry_check(self, key: str) -> Optional[CacheEntry[Any]]:
        return self._load_entry(key)

    def _load_entry(self, key: str) -> Optional[CacheEntry[Any]]:
        raw = self._client.get(self._entry_key(key))
        if raw is None:
            return None
        try:
            return _decode_cache_entry(raw, max_entry_bytes=self._max_entry_bytes)
        except _InvalidCachePayload:
            self._evict_invalid_entry(key)
            return None

    def _evict_invalid_entry(self, key: str) -> None:
        self.delete(key)

    def _entry_key(self, key: str) -> str:
        return f"{self._namespace}:entry:{key}"

    def _tag_key(self, tag: str) -> str:
        return f"{self._namespace}:tag:{tag}"

    def _entry_tags_key(self, key: str) -> str:
        return f"{self._namespace}:entry-tags:{key}"

    @staticmethod
    def _decode_key(value: Any) -> str:
        if isinstance(value, bytes):
            return value.decode("utf-8")
        return str(value)


__all__ = ["CacheBackend", "CacheEntry", "InMemoryCache", "RedisCache"]
