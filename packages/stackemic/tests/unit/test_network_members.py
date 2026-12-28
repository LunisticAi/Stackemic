from __future__ import annotations

import pytest

pytest.importorskip("cryptography")

from stackemic.mesh import MembershipError, ProtocolError
from stackemic.mesh.certificates import issue_certificate, verify_certificate
from stackemic.mesh.identity import public_id
from stackemic.runtime.network.members import (
    MAX_RECORD_BYTES,
    record_from_wire,
    record_to_wire,
    sign_beat,
    sign_record,
    verify_beat,
    verify_record,
)

NOW = 1_760_000_000.0
NETWORK_SEED = bytes(range(32))
NODE_SEED = bytes(range(1, 33))
OTHER_SEED = bytes(range(2, 34))
NODE = public_id(NODE_SEED)
OTHER = public_id(OTHER_SEED)


class FakeRuntime:
    def verify(self, certificate):
        verify_certificate(
            certificate,
            network=public_id(NETWORK_SEED),
            now=NOW + 1,
            max_clock_drift_seconds=300.0,
            revoked_nodes=frozenset(),
            superseded_before={},
        )


def certificate(node=NODE):
    return issue_certificate(
        network_seed=NETWORK_SEED,
        node=node,
        application="app",
        permissions=("runner",),
        tenant=None,
        ttl_seconds=1000.0,
        now=NOW,
    )


def info(node=NODE, **extra):
    return {"application": "app", "certificate": certificate(node).to_json(), **extra}


def test_a_beat_signature_round_trips():
    signature = sign_beat(NODE_SEED, NODE, 7, 3)
    assert verify_beat(NODE, 7, 3, signature)
    assert not verify_beat(NODE, 8, 3, signature)
    assert not verify_beat(NODE, 7, 4, signature)
    assert not verify_beat(OTHER, 7, 3, signature)


def test_a_forged_beat_is_ignored():
    assert not verify_beat(NODE, 7, 3, sign_beat(OTHER_SEED, NODE, 7, 3))
    assert not verify_beat(NODE, 7, 3, "not base64!")
    assert not verify_beat(NODE, 7, 3, "")
    assert not verify_beat("not-a-node-id", 7, 3, sign_beat(NODE_SEED, NODE, 7, 3))


def test_a_signed_record_verifies_and_returns_its_certificate():
    record = sign_record(NODE_SEED, NODE, 1, info())
    assert verify_record(record, FakeRuntime()).node == NODE


def test_a_changed_info_field_fails_the_signature():
    record = sign_record(NODE_SEED, NODE, 1, info(labels=["a"]))
    forged = record_from_wire({**record_to_wire(record), "info": info(labels=["b"])})
    with pytest.raises(ProtocolError, match="signature is not valid"):
        verify_record(forged, FakeRuntime())


def test_a_certificate_that_names_another_node_is_refused():
    record = sign_record(NODE_SEED, NODE, 1, info(node=OTHER))
    with pytest.raises(MembershipError, match="does not name the node"):
        verify_record(record, FakeRuntime())


def test_a_record_larger_than_32_kib_is_refused():
    wire = record_to_wire(sign_record(NODE_SEED, NODE, 1, info(blob="x" * MAX_RECORD_BYTES)))
    with pytest.raises(ProtocolError, match="malformed"):
        record_from_wire(wire)


@pytest.mark.parametrize(
    "mutate",
    [
        lambda w: "text",
        lambda w: {**w, "version": 0},
        lambda w: {**w, "version": True},
        lambda w: {**w, "info": []},
        lambda w: {**w, "node": 1},
    ],
)
def test_a_malformed_wire_record_is_refused(mutate):
    wire = record_to_wire(sign_record(NODE_SEED, NODE, 1, info()))
    with pytest.raises(ProtocolError, match="malformed"):
        record_from_wire(mutate(wire))


def test_the_wire_round_trip_keeps_the_record():
    record = sign_record(NODE_SEED, NODE, 3, info(labels=["a"]))
    assert record_from_wire(record_to_wire(record)) == record


def test_revocations_give_the_largest_cutoff_per_node():
    from types import SimpleNamespace

    from stackemic.runtime.network.runtime import NetworkRuntime

    rows = [
        {"node_id": "a", "issued_before": None},
        {"node_id": "b", "issued_before": 5.0},
        {"node_id": "b", "issued_before": 9.0},
        {"node_id": "b", "issued_before": 7.0},
    ]
    runtime = SimpleNamespace(_revocation_list=lambda: rows)

    assert NetworkRuntime.revocations(runtime) == (frozenset({"a"}), {"b": 9.0})
