from __future__ import annotations

import pytest
from stackemic.plugins.auth import APIKeyProvider, BaseAPIKey, generate_api_key


class IndexedAPIKey(BaseAPIKey):
    __tablename__ = "indexed_api_keys"


def test_set_key_persists_locator_and_hash_only() -> None:
    record = BaseAPIKey()
    raw_key = generate_api_key()

    record.set_key(raw_key)

    assert record.key_locator == raw_key.split("_", 2)[1]
    assert isinstance(record.key_hash, str)
    assert record.key_hash != raw_key
    assert raw_key not in record.key_hash
    assert "key" not in BaseAPIKey.__fields__
    assert "key_prefix" not in BaseAPIKey.__fields__


def test_locator_has_unique_database_index() -> None:
    indexes = [
        index
        for index in IndexedAPIKey.__table__.indexes
        if tuple(column.name for column in index.columns) == ("key_locator",)
    ]

    assert len(indexes) == 1
    assert indexes[0].unique is True


def test_verify_key_accepts_matching_raw_key() -> None:
    record = BaseAPIKey()
    raw_key = generate_api_key()

    record.set_key(raw_key)

    assert record.verify_key(raw_key) is True


def test_verify_key_rejects_non_matching_raw_key() -> None:
    record = BaseAPIKey()
    raw_key = generate_api_key()

    record.set_key(raw_key)

    assert record.verify_key(generate_api_key()) is False


def test_verify_key_rejects_different_secret_with_same_locator() -> None:
    record = BaseAPIKey()
    raw_key = "sk_0123456789abcdef_" + ("a" * 32)
    record.set_key(raw_key)

    assert record.verify_key("sk_0123456789abcdef_" + ("b" * 32)) is False


def test_set_key_rejects_removed_legacy_key_format() -> None:
    record = BaseAPIKey()

    with pytest.raises(ValueError, match="malformed API key"):
        record.set_key("sk_legacy-secret")


class _Request:
    def __init__(self, raw_key: str) -> None:
        self.headers = {"X-API-Key": raw_key}


@pytest.mark.asyncio
async def test_provider_rejects_base_api_key_model_without_user_relationship() -> None:
    raw_key = generate_api_key()
    record = IndexedAPIKey(name="ci", user_id=1)
    record.set_key(raw_key)

    async def load(_locator: str) -> IndexedAPIKey:
        return record

    provider = APIKeyProvider(key_loader=load)

    with pytest.raises(TypeError, match="must expose a `user` attribute"):
        await provider.authenticate(_Request(raw_key))

    assert record.last_used_at is None
