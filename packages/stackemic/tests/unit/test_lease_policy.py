"""The lease policy: the permissions that a holder needs, checked by the authority."""

from __future__ import annotations

import pytest
from stackemic.runtime.leases import LeaseRefused
from stackemic.runtime.leases.authority import LeaseAuthority, MemoryLeaseStore
from stackemic.runtime.leases.clock import ManualClock
from stackemic.runtime.leases.policy import LeasePolicy

APP = "app"
TTL = 10.0

POLICY = LeasePolicy(
    names={"network.probe": ("runner",)},
    prefixes={"svc.": ("runner",), "svc.admin.": ("admin",), "network.": ("client",)},
)


@pytest.mark.parametrize(
    ("name", "required"),
    [
        ("network.probe", ("runner",)),
        ("network.probe2", ("client",)),
        ("svc.a", ("runner",)),
        ("svc.admin.a", ("admin",)),
        ("other", ()),
    ],
)
def test_an_exact_name_wins_then_the_longest_prefix(name, required) -> None:
    assert POLICY.required(name) == required


def test_one_of_the_roles_is_enough() -> None:
    policy = LeasePolicy(prefixes={"svc.": ("admin", "runner")})
    assert policy.allows("svc.a", frozenset({"runner"}))
    assert not policy.allows("svc.a", frozenset({"client"}))
    assert LeasePolicy().allows("svc.a", frozenset())


def _authority() -> tuple[LeaseAuthority, MemoryLeaseStore, ManualClock]:
    store = MemoryLeaseStore()
    clock = ManualClock()
    return LeaseAuthority(store, clock=clock, grace_seconds=2.0, policy=POLICY), store, clock


def test_a_holder_with_the_role_acquires_and_renews_a_reserved_name() -> None:
    authority, _, clock = _authority()
    record = authority.acquire(APP, "svc.a", "n1", "r1", TTL, {}, permissions=frozenset({"runner"}))
    assert record is not None and record.token == 1
    clock.advance(TTL / 2)
    assert authority.renew(APP, "svc.a", "n1", 1, "r1", permissions=frozenset({"runner"}))


def test_a_caller_without_the_role_is_refused_and_the_store_does_not_change() -> None:
    authority, store, _ = _authority()
    with pytest.raises(LeaseRefused, match="'svc.a' needs the permission runner"):
        authority.acquire(APP, "svc.a", "n1", "r1", TTL, {}, permissions=frozenset({"client"}))
    assert store.read(APP, "svc.a") is None
    with pytest.raises(LeaseRefused):
        authority.acquire(APP, "svc.a", "n1", "r1", TTL, {})


def test_a_renewal_without_the_role_answers_false_and_the_holder_still_releases() -> None:
    authority, store, clock = _authority()
    authority.acquire(APP, "svc.a", "n1", "r1", TTL, {}, permissions=frozenset({"runner"}))
    clock.advance(TTL / 2)
    assert not authority.renew(APP, "svc.a", "n1", 1, "r1", permissions=frozenset({"client"}))
    # The refused renewal does not extend the deadline: another node takes over at ttl + grace.
    clock.advance(TTL / 2 + 2.0 + 0.01)
    taken = authority.acquire(APP, "svc.a", "n2", "r2", TTL, {}, permissions=frozenset({"runner"}))
    assert taken is not None and taken.token == 2
    assert authority.release(APP, "svc.a", "n2", 2, "r2")
    assert store.read(APP, "svc.a").holder is None  # type: ignore[union-attr]


def test_a_name_outside_every_prefix_needs_no_role() -> None:
    authority, _, _ = _authority()
    assert authority.acquire(APP, "other", "n1", "r1", TTL, {}) is not None
    assert authority.renew(APP, "other", "n1", 1, "r1")
