from __future__ import annotations

import fnmatch
import json
import pickle
from typing import Any

import pytest
from stackemic.plugins.caching import CacheEntry, RedisCache


class _FakeRedis:
    def __init__(self) -> None:
        self.data: dict[Any, Any] = {}
        self.sets: dict[Any, set[Any]] = {}
        self.expirations: dict[Any, int | None] = {}
        self.eval_calls = 0
        self.scan_iter_calls = 0
        self.unlink_calls = 0
        self.max_unlink_batch = 0
        self.fail_next_eval = False

    def reset_commands(self) -> None:
        self.eval_calls = 0
        self.scan_iter_calls = 0
        self.unlink_calls = 0
        self.max_unlink_batch = 0

    def eval(self, script: str, numkeys: int, *values: Any) -> int:
        self.eval_calls += 1
        if self.fail_next_eval:
            self.fail_next_eval = False
            raise RuntimeError("interrupted")
        keys = list(values[:numkeys])
        args = list(values[numkeys:])
        if "stackemic:set:v1" in script:
            entry_key, reverse_key, *tag_keys = keys
            logical_key, payload, ttl, tag_prefix = args
            old_tag_keys = self.smembers(reverse_key)
            if not old_tag_keys and self.get(entry_key) is not None:
                try:
                    envelope = json.loads(self.get(entry_key).decode("utf-8"))
                    old_tag_keys = {f"{tag_prefix}{tag}" for tag in envelope["entry"]["tags"]}
                except (KeyError, TypeError, ValueError, UnicodeDecodeError):
                    old_tag_keys = set()
            for old_tag_key in old_tag_keys:
                self.srem(old_tag_key, logical_key)
            self.delete(reverse_key)
            kwargs = {"ex": int(ttl)} if int(ttl) > 0 else {}
            self.set(entry_key, payload, **kwargs)
            for tag_key in tag_keys:
                self.sadd(tag_key, logical_key)
                self.sadd(reverse_key, tag_key)
            return 1
        if "stackemic:delete:v1" in script:
            entry_key, reverse_key = keys
            logical_key, tag_prefix = args
            tag_keys = self.smembers(reverse_key)
            if not tag_keys and self.get(entry_key) is not None:
                try:
                    envelope = json.loads(self.get(entry_key).decode("utf-8"))
                    tag_keys = {f"{tag_prefix}{tag}" for tag in envelope["entry"]["tags"]}
                except (KeyError, TypeError, ValueError, UnicodeDecodeError):
                    tag_keys = set()
            for tag_key in tag_keys:
                self.srem(tag_key, logical_key)
            self.delete(reverse_key)
            return int(bool(self.delete(entry_key)))
        if "stackemic:invalidate-tags:v1" in script:
            entry_prefix, reverse_prefix, tag_prefix = args
            logical_keys: set[Any] = set()
            for tag_key in keys:
                logical_keys.update(self.smembers(tag_key))
            count = 0
            for logical_key in logical_keys:
                reverse_key = f"{reverse_prefix}{logical_key}"
                tag_keys = self.smembers(reverse_key)
                entry_key = f"{entry_prefix}{logical_key}"
                if not tag_keys and self.get(entry_key) is not None:
                    try:
                        envelope = json.loads(self.get(entry_key).decode("utf-8"))
                        tag_keys = {f"{tag_prefix}{tag}" for tag in envelope["entry"]["tags"]}
                    except (KeyError, TypeError, ValueError, UnicodeDecodeError):
                        tag_keys = set()
                for tag_key in tag_keys:
                    self.srem(tag_key, logical_key)
                self.delete(reverse_key)
                count += int(bool(self.delete(entry_key)))
            self.delete(*keys)
            return count
        raise AssertionError("unknown Lua script")

    def get(self, key: Any) -> Any:
        return self.data.get(key)

    def set(self, key: Any, value: Any, **kwargs: Any) -> None:
        self.data[key] = value
        self.expirations[key] = kwargs.get("ex")

    def delete(self, *keys: Any) -> int:
        deleted = 0
        for key in keys:
            if key in self.data:
                del self.data[key]
                self.expirations.pop(key, None)
                deleted += 1
            if key in self.sets:
                del self.sets[key]
                deleted += 1
        return deleted

    def unlink(self, *keys: Any) -> int:
        self.unlink_calls += 1
        self.max_unlink_batch = max(self.max_unlink_batch, len(keys))
        return self.delete(*keys)

    def sadd(self, key: Any, *values: Any) -> None:
        self.sets.setdefault(key, set()).update(values)

    def srem(self, key: Any, *values: Any) -> None:
        members = self.sets.get(key)
        if members is None:
            return
        members.difference_update(values)
        if not members:
            del self.sets[key]

    def smembers(self, key: Any) -> set[Any]:
        return set(self.sets.get(key, set()))

    def scan_iter(self, *, match: str) -> Any:
        self.scan_iter_calls += 1
        for key in [*self.data, *self.sets]:
            if fnmatch.fnmatch(str(key), match):
                yield key


def _entry_key(namespace: str, key: str) -> str:
    return f"{namespace}:entry:{key}"


def _reverse_key(namespace: str, key: str) -> str:
    return f"{namespace}:entry-tags:{key}"


@pytest.mark.parametrize(
    "value",
    [
        None,
        True,
        False,
        0,
        -17,
        3.5,
        "",
        "héllo",
        ["item", 2, None, {"ok": True}],
        {
            "string": "value",
            "integer": 3,
            "float": 1.25,
            "boolean": False,
            "null": None,
            "nested": {"items": [1, 2, 3]},
        },
    ],
)
def test_json_safe_values_metadata_and_tags_round_trip(value: Any) -> None:
    client = _FakeRedis()
    cache = RedisCache(client, namespace="codec")
    expected = CacheEntry(
        value=value,
        created_at=4_000_000_000.25,
        ttl=60.75,
        tags={"articles", "public"},
    )

    cache.set("response", expected)

    raw = client.get(_entry_key("codec", "response"))
    envelope = json.loads(raw.decode("utf-8"))
    assert envelope["codec"] == "stackemic.redis-cache-entry"
    assert envelope["version"] == 1
    assert envelope["entry"]["tags"] == ["articles", "public"]
    assert client.expirations[_entry_key("codec", "response")] == 60
    assert client.smembers("codec:tag:articles") == {"response"}
    assert client.smembers("codec:tag:public") == {"response"}
    assert cache.get("response") == expected


def test_none_ttl_and_text_decoding_client_round_trip() -> None:
    client = _FakeRedis()
    cache = RedisCache(client, namespace="text")
    expected = CacheEntry(value={"ok": True}, created_at=42.0, ttl=None)
    cache.set("response", expected)
    key = _entry_key("text", "response")
    client.data[key] = client.data[key].decode("utf-8")

    assert cache.get("response") == expected
    assert client.expirations[key] is None


@pytest.mark.parametrize(
    "raw",
    [
        b"",
        b"not-json",
        b"\xff\xfe",
        b'{"codec":"stackemic.redis-cache-entry","version":1}',
        b'{"codec":"legacy","version":1,"entry":{}}',
        b'{"codec":"stackemic.redis-cache-entry","version":2,"entry":{}}',
        (
            b'{"codec":"stackemic.redis-cache-entry","version":1,"entry":'
            b'{"value":null,"created_at":1,"ttl":null,"tags":[]},"extra":true}'
        ),
        (
            b'{"codec":"stackemic.redis-cache-entry","version":1,"entry":'
            b'{"value":null,"created_at":true,"ttl":null,"tags":[]}}'
        ),
        (
            b'{"codec":"stackemic.redis-cache-entry","version":1,"entry":'
            b'{"value":null,"created_at":1,"ttl":"60","tags":[]}}'
        ),
        (
            b'{"codec":"stackemic.redis-cache-entry","version":1,"entry":'
            b'{"value":null,"created_at":1,"ttl":null,"tags":["a","a"]}}'
        ),
        (
            b'{"codec":"stackemic.redis-cache-entry","version":1,"entry":'
            b'{"value":null,"created_at":1,"ttl":null,"tags":[1]}}'
        ),
        (
            b'{"codec":"stackemic.redis-cache-entry","version":1,"entry":'
            + b'{"value":null,"created_at":'
            + (b"9" * 400)
            + b',"ttl":null,"tags":[]}}'
        ),
        (
            b'{"codec":"stackemic.redis-cache-entry","version":1,"entry":'
            + b'{"value":null,"created_at":1,"ttl":'
            + (b"9" * 400)
            + b',"tags":[]}}'
        ),
        (
            b'{"codec":"stackemic.redis-cache-entry","version":1,"entry":'
            b'{"value":NaN,"created_at":1,"ttl":null,"tags":[]}}'
        ),
        (
            b'{"codec":"stackemic.redis-cache-entry","codec":"duplicate","version":1,'
            b'"entry":{"value":null,"created_at":1,"ttl":null,"tags":[]}}'
        ),
    ],
)
def test_invalid_or_corrupt_payload_is_a_miss_and_is_fully_evicted(raw: bytes) -> None:
    client = _FakeRedis()
    cache = RedisCache(client, namespace="secure")
    key = _entry_key("secure", "victim")
    cache.set("victim", CacheEntry(value="valid", created_at=1.0, tags={"old"}))
    client.set(key, raw)
    client.sadd("other:tag:old", "victim")

    assert cache.get("victim") is None
    assert client.get(key) is None
    assert client.smembers("secure:tag:old") == set()
    assert client.smembers("other:tag:old") == {"victim"}


def test_legacy_pickle_is_a_miss_and_is_evicted() -> None:
    client = _FakeRedis()
    cache = RedisCache(client, namespace="legacy")
    key = _entry_key("legacy", "entry")
    cache.set("entry", CacheEntry(value="valid", created_at=1.0, tags={"old"}))
    client.set(key, pickle.dumps(CacheEntry(value={"old": True}, created_at=1.0)))

    assert cache.get_without_expiry_check("entry") is None
    assert client.get(key) is None
    assert client.smembers("legacy:tag:old") == set()


_pickle_payload_executed = False


def _mark_pickle_payload_executed() -> None:
    global _pickle_payload_executed
    _pickle_payload_executed = True


class _MaliciousPickle:
    def __reduce__(self) -> tuple[Any, tuple[()]]:
        return (_mark_pickle_payload_executed, ())


def test_malicious_pickle_reduce_is_never_executed() -> None:
    global _pickle_payload_executed
    client = _FakeRedis()
    cache = RedisCache(client, namespace="malicious")
    payload = pickle.dumps(_MaliciousPickle())
    _pickle_payload_executed = False
    client.set(_entry_key("malicious", "entry"), payload)

    assert cache.get("entry") is None
    assert _pickle_payload_executed is False
    assert client.get(_entry_key("malicious", "entry")) is None


def test_oversized_persisted_payload_is_a_miss_and_is_evicted_before_decoding() -> None:
    client = _FakeRedis()
    cache = RedisCache(client, namespace="bounded", max_entry_bytes=128)
    key = _entry_key("bounded", "entry")
    cache.set("entry", CacheEntry(value="ok", created_at=1.0, tags={"large"}))
    client.set(key, b"x" * 129)

    assert cache.get("entry") is None
    assert client.get(key) is None
    assert client.smembers("bounded:tag:large") == set()


def test_oversized_value_is_rejected_without_overwriting_existing_entry() -> None:
    client = _FakeRedis()
    cache = RedisCache(client, namespace="bounded", max_entry_bytes=256)
    original = CacheEntry(value="small", created_at=1.0, tags={"safe"})
    cache.set("entry", original)

    with pytest.raises(ValueError, match="exceeds maximum size"):
        cache.set("entry", CacheEntry(value="x" * 512, created_at=2.0, tags={"large"}))

    assert cache.get("entry") == original
    assert client.smembers("bounded:tag:safe") == {"entry"}
    assert client.smembers("bounded:tag:large") == set()


@pytest.mark.parametrize(
    "value",
    [
        object(),
        ("tuple",),
        {"set"},
        {1: "non-string-key"},
        float("nan"),
        float("inf"),
    ],
)
def test_non_json_safe_values_are_rejected_without_writing(value: Any) -> None:
    client = _FakeRedis()
    cache = RedisCache(client, namespace="strict")

    with pytest.raises(TypeError):
        cache.set("entry", CacheEntry(value=value, created_at=1.0, tags={"unsafe"}))

    assert client.get(_entry_key("strict", "entry")) is None
    assert client.smembers("strict:tag:unsafe") == set()


@pytest.mark.parametrize(
    "entry",
    [
        CacheEntry(value=None, created_at=True),
        CacheEntry(value=None, created_at=10**400),
        CacheEntry(value=None, created_at=1.0, ttl=True),
        CacheEntry(value=None, created_at=1.0, ttl=10**400),
        CacheEntry(value=None, created_at=1.0, tags={"valid", 1}),  # type: ignore[arg-type]
    ],
)
def test_invalid_entry_metadata_is_rejected_without_writing(entry: CacheEntry[Any]) -> None:
    client = _FakeRedis()
    cache = RedisCache(client, namespace="metadata")

    with pytest.raises(TypeError):
        cache.set("entry", entry)

    assert client.get(_entry_key("metadata", "entry")) is None


def test_cyclic_json_container_is_rejected_without_writing() -> None:
    client = _FakeRedis()
    cache = RedisCache(client, namespace="strict")
    value: list[Any] = []
    value.append(value)

    with pytest.raises(TypeError, match="nested containers"):
        cache.set("entry", CacheEntry(value=value, created_at=1.0))

    assert client.get(_entry_key("strict", "entry")) is None


@pytest.mark.parametrize("max_entry_bytes", [0, -1])
def test_max_entry_bytes_must_be_positive(max_entry_bytes: int) -> None:
    with pytest.raises(ValueError, match="positive integer"):
        RedisCache(_FakeRedis(), max_entry_bytes=max_entry_bytes)


@pytest.mark.parametrize("max_entry_bytes", [True, 1.5, "128"])
def test_max_entry_bytes_must_be_an_integer(max_entry_bytes: Any) -> None:
    with pytest.raises(TypeError, match="positive integer"):
        RedisCache(_FakeRedis(), max_entry_bytes=max_entry_bytes)


def test_expired_entry_removes_payload_and_tag_memberships() -> None:
    client = _FakeRedis()
    cache = RedisCache(client, namespace="expiry")
    cache.set(
        "entry",
        CacheEntry(value={"stale": True}, created_at=1.0, ttl=1.0, tags={"expired"}),
    )

    assert cache.get("entry") is None
    assert client.get(_entry_key("expiry", "entry")) is None
    assert client.smembers("expiry:tag:expired") == set()


def test_tag_invalidation_remains_scoped_to_the_cache_namespace() -> None:
    client = _FakeRedis()
    first = RedisCache(client, namespace="first")
    second = RedisCache(client, namespace="second")
    first.set("shared", CacheEntry(value="first", created_at=1.0, tags={"group"}))
    second.set("shared", CacheEntry(value="second", created_at=1.0, tags={"group"}))

    assert first.invalidate_tags({"group"}) == 1
    assert first.get("shared") is None
    assert second.get("shared") == CacheEntry(
        value="second",
        created_at=1.0,
        ttl=None,
        tags={"group"},
    )


def test_set_updates_payload_and_tag_indexes_in_one_atomic_command() -> None:
    client = _FakeRedis()
    cache = RedisCache(client, namespace="atomic")
    cache.set("entry", CacheEntry(value="old", created_at=1.0, tags={"old"}))
    before_data = dict(client.data)
    before_sets = {key: set(value) for key, value in client.sets.items()}
    client.reset_commands()
    client.fail_next_eval = True

    with pytest.raises(RuntimeError, match="interrupted"):
        cache.set("entry", CacheEntry(value="new", created_at=2.0, tags={"new", "shared"}))

    assert client.eval_calls == 1
    assert client.data == before_data
    assert client.sets == before_sets

    client.reset_commands()
    cache.set("entry", CacheEntry(value="new", created_at=2.0, tags={"new", "shared"}))
    assert client.eval_calls == 1
    assert client.smembers("atomic:tag:old") == set()
    assert client.smembers(_reverse_key("atomic", "entry")) == {
        "atomic:tag:new",
        "atomic:tag:shared",
    }


def test_set_after_payload_expiry_removes_old_tag_memberships() -> None:
    client = _FakeRedis()
    cache = RedisCache(client, namespace="expiry-index")
    cache.set(
        "entry",
        CacheEntry(value="old", created_at=1.0, ttl=1.0, tags={"old"}),
    )
    client.delete(_entry_key("expiry-index", "entry"))

    cache.set("entry", CacheEntry(value="new", created_at=2.0, tags={"new"}))

    assert client.smembers("expiry-index:tag:old") == set()
    assert cache.invalidate_tags({"old"}) == 0
    assert cache.get("entry") == CacheEntry(value="new", created_at=2.0, tags={"new"})


def test_set_migrates_legacy_entry_without_reverse_index() -> None:
    client = _FakeRedis()
    cache = RedisCache(client, namespace="legacy-index")
    cache.set(
        "entry",
        CacheEntry(value="old", created_at=1.0, tags={"old", "shared"}),
    )
    client.delete(_reverse_key("legacy-index", "entry"))

    cache.set("entry", CacheEntry(value="new", created_at=2.0, tags={"new"}))

    assert client.smembers("legacy-index:tag:old") == set()
    assert client.smembers("legacy-index:tag:shared") == set()
    assert client.smembers("legacy-index:tag:new") == {"entry"}


@pytest.mark.parametrize("key_count", [1, 10, 1_000, 10_000])
def test_tag_invalidation_uses_one_atomic_network_command(key_count: int) -> None:
    client = _FakeRedis()
    cache = RedisCache(client, namespace="scale")
    for index in range(key_count):
        cache.set(
            f"key-{index}",
            CacheEntry(value=index, created_at=1.0, tags={"group", f"bucket-{index % 10}"}),
        )
    client.reset_commands()

    assert cache.invalidate_tags({"group"}) == key_count
    assert client.eval_calls == 1
    assert client.scan_iter_calls == 0


def test_interrupted_tag_invalidation_leaves_payloads_and_indexes_consistent() -> None:
    client = _FakeRedis()
    cache = RedisCache(client, namespace="interrupt")
    for index in range(10):
        cache.set(
            f"key-{index}",
            CacheEntry(value=index, created_at=1.0, tags={"group"}),
        )
    before_data = dict(client.data)
    before_sets = {key: set(value) for key, value in client.sets.items()}
    client.fail_next_eval = True

    with pytest.raises(RuntimeError, match="interrupted"):
        cache.invalidate_tags({"group"})

    assert client.data == before_data
    assert client.sets == before_sets


def test_clear_unlinks_scanned_keys_in_bounded_batches() -> None:
    client = _FakeRedis()
    cache = RedisCache(client, namespace="clear")
    for index in range(2_501):
        cache.set(f"key-{index}", CacheEntry(value=index, created_at=1.0, tags={"all"}))
    client.reset_commands()

    cache.clear()

    assert client.scan_iter_calls == 1
    assert client.unlink_calls == 6
    assert client.max_unlink_batch <= 1_000
    assert not client.data
    assert not client.sets


def test_invalid_payload_cleanup_uses_reverse_index_without_tag_scan() -> None:
    client = _FakeRedis()
    cache = RedisCache(client, namespace="cleanup")
    cache.set("entry", CacheEntry(value="valid", created_at=1.0, tags={"one", "two"}))
    client.set(_entry_key("cleanup", "entry"), b"invalid")
    client.reset_commands()

    assert cache.get("entry") is None
    assert client.eval_calls == 1
    assert client.scan_iter_calls == 0
    assert client.smembers("cleanup:tag:one") == set()
    assert client.smembers("cleanup:tag:two") == set()
