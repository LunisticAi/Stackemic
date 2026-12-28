from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from stackemic.plugins.auth.providers.api_keys import APIKeyProvider

RAW_KEY = "sk_0123456789abcdef_" + ("s" * 32)


class Req:
    def __init__(self):
        self.headers = {"X-API-Key": RAW_KEY}
        self.query_params = {"api_key": "k2"}


@dataclass
class _HashedKeyRecord:
    key_locator: str
    user: object
    is_active: bool = True
    accepted_key: str = RAW_KEY

    def __post_init__(self) -> None:
        self.calls = 0

    def verify_key(self, raw_key: str) -> bool:
        self.calls += 1
        return raw_key == self.accepted_key


@pytest.mark.asyncio
async def test_query_key_is_ignored() -> None:
    async def load(_):
        return None

    provider = APIKeyProvider(key_loader=load)
    req = Req()
    req.headers = {}

    user = await provider.authenticate(req)
    assert user is None


@pytest.mark.asyncio
async def test_provider_authenticates_only_through_verify_key_path() -> None:
    expected_user = object()
    record = _HashedKeyRecord(key_locator="0123456789abcdef", user=expected_user)
    seen_locator = {"value": ""}

    async def load(locator: str):
        seen_locator["value"] = locator
        return record

    provider = APIKeyProvider(key_loader=load)
    req = Req()
    req.headers = {"X-API-Key": record.accepted_key}

    user = await provider.authenticate(req)

    assert user is expected_user
    assert seen_locator["value"] == "0123456789abcdef"
    assert record.calls == 1


@pytest.mark.asyncio
async def test_provider_rejects_malformed_key_without_database_lookup() -> None:
    load_calls = 0

    async def load(_locator: str):
        nonlocal load_calls
        load_calls += 1
        return None

    provider = APIKeyProvider(key_loader=load)
    req = Req()
    req.headers = {"X-API-Key": "sk_legacy-secret"}

    assert await provider.authenticate(req) is None
    assert load_calls == 0


@pytest.mark.asyncio
async def test_provider_never_scans_loader_sequences() -> None:
    record = _HashedKeyRecord(key_locator="0123456789abcdef", user=object())

    async def load(_locator: str):
        return [record, record]

    provider = APIKeyProvider(key_loader=load)

    assert await provider.authenticate(Req()) is None
    assert record.calls == 0


@pytest.mark.asyncio
async def test_provider_rejects_revoked_key_after_one_verification() -> None:
    record = _HashedKeyRecord(
        key_locator="0123456789abcdef",
        user=object(),
        is_active=False,
    )

    async def load(_locator: str):
        return record

    provider = APIKeyProvider(key_loader=load)

    assert await provider.authenticate(Req()) is None
    assert record.calls == 1


@pytest.mark.asyncio
async def test_provider_rejects_expired_key_after_one_verification() -> None:
    record = _HashedKeyRecord(key_locator="0123456789abcdef", user=object())
    record.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)

    async def load(_locator: str):
        return record

    provider = APIKeyProvider(key_loader=load)

    assert await provider.authenticate(Req()) is None
    assert record.calls == 1


@pytest.mark.asyncio
async def test_locator_collision_never_authenticates_wrong_secret() -> None:
    record = _HashedKeyRecord(
        key_locator="0123456789abcdef",
        user=object(),
        accepted_key="sk_0123456789abcdef_" + ("x" * 32),
    )

    async def load(_locator: str):
        return record

    provider = APIKeyProvider(key_loader=load)

    assert await provider.authenticate(Req()) is None
    assert record.calls == 1


@pytest.mark.asyncio
async def test_provider_fails_closed_when_candidate_has_no_verify_key() -> None:
    class LegacyRecord:
        def __init__(self):
            self.user = object()
            self.key = "sk_legacy"

    async def load(_prefix: str):
        return LegacyRecord()

    provider = APIKeyProvider(key_loader=load)
    req = Req()
    req.headers = {"X-API-Key": "sk_0123456789abcdef_" + ("l" * 32)}

    user = await provider.authenticate(req)
    assert user is None


@pytest.mark.asyncio
async def test_provider_raises_when_verified_record_declares_no_user() -> None:
    class RecordWithoutUser:
        user_id = 7

        def verify_key(self, raw_key: str) -> bool:
            return raw_key == RAW_KEY

    async def load(_locator: str):
        return RecordWithoutUser()

    provider = APIKeyProvider(key_loader=load)

    with pytest.raises(TypeError, match="must expose a `user` attribute"):
        await provider.authenticate(Req())


@pytest.mark.asyncio
async def test_provider_never_reports_missing_user_for_an_unverified_key() -> None:
    class RecordWithoutUser:
        def verify_key(self, _raw_key: str) -> bool:
            return False

    async def load(_locator: str):
        return RecordWithoutUser()

    provider = APIKeyProvider(key_loader=load)

    assert await provider.authenticate(Req()) is None


@pytest.mark.asyncio
async def test_provider_returns_none_when_declared_user_is_absent() -> None:
    record = _HashedKeyRecord(key_locator="0123456789abcdef", user=None)

    async def load(_locator: str):
        return record

    provider = APIKeyProvider(key_loader=load)

    assert await provider.authenticate(Req()) is None
    assert record.calls == 1


def test_extract_key_is_header_only() -> None:
    provider = APIKeyProvider(key_loader=lambda _: None)  # type: ignore[arg-type]
    req = Req()
    req.headers = {}

    assert provider.extract_key(req) is None


@pytest.mark.asyncio
async def test_a_key_of_an_inactive_user_is_refused() -> None:
    record = _HashedKeyRecord(
        key_locator="0123456789abcdef",
        user=SimpleNamespace(id=1, is_active=False),
    )

    async def load(_locator: str):
        return record

    provider = APIKeyProvider(key_loader=load)

    assert await provider.authenticate(Req()) is None
    assert record.calls == 1


@pytest.mark.asyncio
async def test_a_key_without_a_user_is_refused() -> None:
    record = _HashedKeyRecord(key_locator="0123456789abcdef", user=None)

    async def load(_locator: str):
        return record

    provider = APIKeyProvider(key_loader=load)

    assert await provider.authenticate(Req()) is None
    assert record.calls == 1
