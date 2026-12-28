from __future__ import annotations

from stackemic.runtime.leases.authority import LeaseAuthority, MemoryLeaseStore
from stackemic.runtime.leases.clock import ManualClock

APP = "app"
NAME = "network.x"
TTL = 10.0
GRACE = 2.0


def _authority(
    clock: ManualClock, store: MemoryLeaseStore | None = None
) -> tuple[LeaseAuthority, MemoryLeaseStore]:
    store = store if store is not None else MemoryLeaseStore()
    return LeaseAuthority(store, clock=clock, grace_seconds=GRACE), store


def _acquire(authority: LeaseAuthority, holder: str, request_id: str):
    return authority.acquire(APP, NAME, holder, request_id, TTL, {})


def test_two_acquires_of_one_name_give_one_record() -> None:
    authority, store = _authority(ManualClock())
    first = _acquire(authority, "a", "r1")
    second = _acquire(authority, "b", "r2")
    assert first is not None and first.token == 1
    assert second is None
    assert store.read(APP, NAME).holder == "a"  # type: ignore[union-attr]


def test_takeover_is_refused_before_ttl_plus_grace_and_accepted_after() -> None:
    clock = ManualClock()
    authority, _ = _authority(clock)
    _acquire(authority, "a", "r1")
    clock.advance(TTL + GRACE - 0.01)
    assert _acquire(authority, "b", "r2") is None
    clock.advance(0.02)
    taken = _acquire(authority, "b", "r2")
    assert taken is not None and taken.token == 2 and taken.holder == "b"


def test_a_retry_with_the_same_request_id_returns_the_same_token() -> None:
    authority, _ = _authority(ManualClock())
    first = _acquire(authority, "a", "r1")
    again = _acquire(authority, "a", "r1")
    assert first is not None and again is not None
    assert again.token == first.token


def test_a_different_request_id_of_the_same_holder_is_refused() -> None:
    authority, _ = _authority(ManualClock())
    _acquire(authority, "a", "r1")
    assert _acquire(authority, "a", "r2") is None


def test_renew_extends_the_deadline_and_refuses_a_stale_token() -> None:
    clock = ManualClock()
    authority, _ = _authority(clock)
    record = _acquire(authority, "a", "r1")
    assert record is not None
    assert authority.renew(APP, NAME, "a", record.token + 1, "r1") is False
    assert authority.renew(APP, NAME, "b", record.token, "r1") is False
    clock.advance(TTL - 1)
    assert authority.renew(APP, NAME, "a", record.token, "r1") is True
    clock.advance(TTL - 1)
    assert _acquire(authority, "b", "r2") is None


def test_renew_after_the_deadline_is_refused_without_grace() -> None:
    clock = ManualClock()
    authority, _ = _authority(clock)
    record = _acquire(authority, "a", "r1")
    assert record is not None
    clock.advance(TTL)
    assert authority.renew(APP, NAME, "a", record.token, "r1") is False


def test_release_allows_an_immediate_acquire_and_keeps_the_token() -> None:
    authority, store = _authority(ManualClock())
    record = _acquire(authority, "a", "r1")
    assert record is not None
    assert authority.release(APP, NAME, "a", record.token, "r1") is True
    assert authority.release(APP, NAME, "a", record.token, "r1") is False
    freed = store.read(APP, NAME)
    assert freed is not None and freed.holder is None and freed.token == record.token
    taken = _acquire(authority, "b", "r2")
    assert taken is not None and taken.token == record.token + 1


def test_force_release_increments_the_token() -> None:
    authority, _ = _authority(ManualClock())
    record = _acquire(authority, "a", "r1")
    assert record is not None
    freed = authority.force_release(APP, NAME)
    assert freed is not None and freed.token == record.token + 1 and freed.holder is None
    assert authority.renew(APP, NAME, "a", record.token, "r1") is False
    assert authority.force_release(APP, "missing") is None


def test_a_new_authority_on_the_same_store_holds_a_lease_for_its_full_ttl() -> None:
    clock = ManualClock(100.0)
    first, store = _authority(clock)
    _acquire(first, "a", "r1")
    clock.advance(TTL - 1)
    restarted, _ = _authority(clock, store)
    clock.advance(TTL + GRACE - 0.01)
    assert _acquire(restarted, "b", "r2") is None
    clock.advance(0.02)
    taken = _acquire(restarted, "b", "r2")
    assert taken is not None and taken.token == 2


def test_get_and_list_filter_by_application_and_prefix() -> None:
    authority, _ = _authority(ManualClock())
    authority.acquire(APP, "a.one", "n", "r1", TTL, {})
    authority.acquire(APP, "b.two", "n", "r2", TTL, {})
    authority.acquire("other", "a.three", "n", "r3", TTL, {})
    assert [r.name for r in authority.list(APP, "a.")] == ["a.one"]
    assert [r.name for r in authority.list(APP)] == ["a.one", "b.two"]
    assert authority.get(APP, "b.two") is not None
    assert authority.get(APP, "missing") is None
