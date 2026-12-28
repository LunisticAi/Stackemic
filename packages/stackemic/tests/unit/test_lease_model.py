from __future__ import annotations

import asyncio

import pytest
from stackemic.mesh.lease_errors import LeaseLost
from stackemic.mesh.leases import (
    MAX_METADATA_BYTES,
    Lease,
    decode_metadata,
    encode_metadata,
    new_request_id,
    validate_lease_name,
    validate_ttl,
)
from stackemic.runtime.leases.clock import ManualClock


def _lease(clock: ManualClock, *, deadline: float = 30.0) -> Lease:
    return Lease(
        name="x",
        token=1,
        holder="node",
        ttl_seconds=30.0,
        metadata={},
        scope="local",
        request_id=new_request_id(),
        lost=asyncio.Event(),
        _deadline=deadline,
        _clock=clock,
    )


@pytest.mark.parametrize("name", ["a", "network.jobs", "a:b/c-d_e.f", "A" * 128])
def test_valid_lease_names_are_accepted(name: str) -> None:
    assert validate_lease_name(name) == name


@pytest.mark.parametrize("name", ["", ".a", "-a", "a b", "a\0b", "A" * 129, 7])
def test_invalid_lease_names_are_refused(name: object) -> None:
    with pytest.raises(ValueError):
        validate_lease_name(name)  # type: ignore[arg-type]


def test_metadata_is_encoded_canonically() -> None:
    assert encode_metadata({"b": 1, "a": [2]}) == '{"a":[2],"b":1}'
    assert encode_metadata(None) == "{}"
    assert decode_metadata('{"a":1}') == {"a": 1}


def test_metadata_over_the_size_limit_is_refused() -> None:
    with pytest.raises(ValueError):
        encode_metadata({"k": "x" * MAX_METADATA_BYTES})
    with pytest.raises(ValueError):
        encode_metadata([1])  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        encode_metadata({"k": object()})


def test_ttl_below_the_minimum_is_refused() -> None:
    assert validate_ttl(1) == 1.0
    for bad in (0.99, 0, -1, True, "3"):
        with pytest.raises(ValueError):
            validate_ttl(bad)  # type: ignore[arg-type]


def test_lease_validity_follows_the_clock_and_the_lost_event() -> None:
    clock = ManualClock()
    lease = _lease(clock)
    assert lease.valid()
    lease.check()
    clock.advance(30.0)
    assert not lease.valid()
    with pytest.raises(LeaseLost):
        lease.check()
    clock2 = ManualClock()
    lease2 = _lease(clock2)
    lease2.lost.set()
    assert not lease2.valid()


def test_transaction_without_a_factory_raises() -> None:
    with pytest.raises(RuntimeError, match="@network"):
        _lease(ManualClock()).transaction()
