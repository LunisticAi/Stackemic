from __future__ import annotations

import json
import os

import pytest
from stackemic.mesh.errors import NetworkConfigError

pytest.importorskip("cryptography")

from stackemic.mesh import Certificate, InviteTicket, MembershipError, PeerAddress, ProtocolError
from stackemic.mesh.certificates import (
    canonical_bytes,
    issue_certificate,
    secret_digest,
    verify_certificate,
)
from stackemic.mesh.identity import public_id

NOW = 1_760_000_000.0
SEED = bytes(range(32))
NETWORK = public_id(SEED)
NODE = public_id(bytes(range(1, 33)))


def issue(**overrides):
    values = dict(
        network_seed=SEED,
        node=NODE,
        application="app",
        permissions=("runner", "client"),
        tenant=None,
        ttl_seconds=1000.0,
        now=NOW,
    )
    values.update(overrides)
    return issue_certificate(**values)


def check(cert, **overrides):
    values = dict(
        network=NETWORK,
        now=NOW + 1,
        max_clock_drift_seconds=300.0,
        revoked_nodes=frozenset(),
        superseded_before={},
    )
    values.update(overrides)
    verify_certificate(cert, **values)


def test_canonical_bytes_ignore_key_order():
    assert (
        canonical_bytes({"b": 1, "a": 2}) == canonical_bytes({"a": 2, "b": 1}) == b'{"a":2,"b":1}'
    )


def test_issue_and_verify():
    cert = issue()
    assert cert.permissions == ("client", "runner")
    assert cert.network == NETWORK and cert.node == NODE
    check(cert)


def test_the_application_is_signed():
    cert = issue(application="shop")
    assert cert.application == "shop"
    assert Certificate.from_json(cert.to_json()).application == "shop"
    check(cert)
    forged = Certificate(**{**cert.__dict__, "application": "other"})
    with pytest.raises(MembershipError):
        check(forged)


def test_json_round_trip():
    cert = issue(tenant="t1")
    assert Certificate.from_json(cert.to_json()) == cert


@pytest.mark.parametrize(
    "text", ["", "[]", '{"body": 1}', '{"body": {}, "signature": "!!"}', "not json"]
)
def test_bad_certificate_json(text):
    with pytest.raises(ProtocolError):
        Certificate.from_json(text)


def test_failures():
    cert = issue()
    with pytest.raises(MembershipError):
        check(cert, network="b" * 64)
    with pytest.raises(MembershipError):
        check(cert, now=NOW + 1000.0)  # expired
    with pytest.raises(MembershipError):
        check(cert, now=NOW - 1000.0)  # issued in the future beyond drift
    with pytest.raises(MembershipError):
        check(cert, revoked_nodes=frozenset({NODE}))
    forged = Certificate(**{**cert.__dict__, "permissions": ("admin",)})
    with pytest.raises(MembershipError):
        check(forged)
    other = issue_certificate(
        network_seed=os.urandom(32),
        node=NODE,
        application="app",
        permissions=("runner",),
        tenant=None,
        ttl_seconds=1000.0,
        now=NOW,
    )
    with pytest.raises(MembershipError):
        check(other)
    versioned = Certificate.from_json(cert.to_json())
    object.__setattr__(versioned, "version", 1)
    with pytest.raises(MembershipError):
        check(versioned)


def test_a_version_2_certificate_is_refused_with_the_repair_message():
    body = {**issue().body(), "v": 2}
    body["roles"] = body.pop("permissions")
    text = json.dumps({"body": body, "signature": ""})
    with pytest.raises(MembershipError, match="On the admin, run 'stackemic network init'"):
        Certificate.from_json(text)


def test_a_certificate_without_permissions_is_refused():
    with pytest.raises(NetworkConfigError, match="at least one permission"):
        issue(permissions=())


def test_a_certificate_takes_any_valid_permission_name():
    assert issue(permissions=("records:read",)).permissions == ("records:read",)
    with pytest.raises(NetworkConfigError, match="invalid name"):
        issue(permissions=("Bad Name",))


def test_ticket_round_trip():
    ticket = InviteTicket(NETWORK, PeerAddress(NODE, None, ("1.2.3.4:9",)), os.urandom(32))
    text = ticket.encode()
    assert text.startswith("stkn1.") and "=" not in text
    assert InviteTicket.decode(text) == ticket
    assert len(secret_digest(ticket.secret)) == 64


@pytest.mark.parametrize("text", ["", "stkn2.AAAA", "stkn1.!!!", "stkn1.e30"])
def test_bad_ticket(text):
    with pytest.raises(ProtocolError):
        InviteTicket.decode(text)


def test_a_certificate_issued_before_the_cutoff_is_superseded():
    from stackemic.mesh import CertificateSupersededError

    cert = issue()
    with pytest.raises(CertificateSupersededError):
        check(cert, superseded_before={NODE: cert.issued_at + 1})


def test_a_certificate_issued_at_the_cutoff_is_valid():
    cert = issue()
    check(cert, superseded_before={NODE: cert.issued_at})
    check(cert, superseded_before={"other": cert.issued_at + 100})


ACCENTED = "caf" + chr(233)


def test_certificate_body_uses_integer_milliseconds():
    cert = issue(now=NOW + 0.0005, ttl_seconds=1.5)
    body = cert.body()
    assert body["v"] == 4
    assert "issued_at" not in body and "expires_at" not in body
    assert body["issued_at_ms"] == 1_760_000_000_001
    assert body["expires_at_ms"] == body["issued_at_ms"] + 1500
    assert type(body["issued_at_ms"]) is int
    assert cert.issued_at == body["issued_at_ms"] / 1000
    assert cert.expires_at == body["expires_at_ms"] / 1000


def test_certificate_issued_in_the_same_millisecond_as_a_cutoff_is_not_superseded():
    cutoff = NOW
    cert = issue(now=NOW + 0.0001)
    check(cert, superseded_before={NODE: cutoff})


def _tampered(**changes):
    cert = issue()
    body = {**cert.body(), **changes}
    return json.dumps({"body": body, "signature": json.loads(cert.to_json())["signature"]})


def test_certificate_refuses_float_timestamps():
    for key in ("issued_at_ms", "expires_at_ms"):
        for value in (1.5, True, -1):
            with pytest.raises(ProtocolError, match="malformed"):
                Certificate.from_json(_tampered(**{key: value}))


def test_certificate_refuses_version_3():
    with pytest.raises(MembershipError, match="version 4"):
        Certificate.from_json(_tampered(v=3))


def test_certificate_refuses_non_ascii_text():
    for key in ("network", "node", "application", "serial", "tenant"):
        with pytest.raises(ProtocolError, match="malformed"):
            Certificate.from_json(_tampered(**{key: ACCENTED}))
    with pytest.raises(ProtocolError, match="malformed"):
        Certificate.from_json(_tampered(permissions=[ACCENTED]))


def test_issue_refuses_non_ascii_application():
    with pytest.raises(NetworkConfigError, match="ASCII"):
        issue(application=ACCENTED)
    with pytest.raises(NetworkConfigError, match="ASCII"):
        issue(tenant=ACCENTED)
