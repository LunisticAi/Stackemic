from __future__ import annotations

import base64
import binascii
import hashlib
import json
import math
import uuid
from dataclasses import dataclass
from typing import Any, Mapping, Sequence

from stackemic.access import AccessError, validate_permission_name

from .errors import (
    CertificateSupersededError,
    MembershipError,
    NetworkConfigError,
    PeerRevokedError,
    ProtocolError,
)
from .identity import public_id, sign, verify
from .transport import PeerAddress

CERTIFICATE_VERSION = 4
TICKET_PREFIX = "stkn1."


def canonical_bytes(value: Mapping[str, Any]) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


@dataclass(frozen=True)
class Certificate:
    network: str
    node: str
    application: str
    permissions: tuple[str, ...]
    tenant: str | None
    issued_at_ms: int
    expires_at_ms: int
    serial: str
    signature: bytes
    version: int = CERTIFICATE_VERSION

    @property
    def issued_at(self) -> float:
        return self.issued_at_ms / 1000

    @property
    def expires_at(self) -> float:
        return self.expires_at_ms / 1000

    def body(self) -> dict[str, Any]:
        return {
            "v": self.version,
            "network": self.network,
            "node": self.node,
            "application": self.application,
            "permissions": list(self.permissions),
            "tenant": self.tenant,
            "issued_at_ms": self.issued_at_ms,
            "expires_at_ms": self.expires_at_ms,
            "serial": self.serial,
        }

    def to_json(self) -> str:
        return json.dumps({"body": self.body(), "signature": _b64(self.signature)})

    @classmethod
    def from_json(cls, text: str) -> "Certificate":
        try:
            outer = json.loads(text)
            body = outer["body"]
            signature = base64.b64decode(outer["signature"], validate=True)
            version = int(body["v"])
            if version != CERTIFICATE_VERSION:
                raise MembershipError(
                    f"certificate version {version} is not supported: this release reads "
                    f"version {CERTIFICATE_VERSION}. On the admin, run 'stackemic network init' "
                    "to sign a new certificate with the network key; join each other node "
                    "again with a new invite"
                )
            permissions = body["permissions"]
            if not isinstance(permissions, list):
                raise TypeError("permissions")
            permissions = [_ascii(name) for name in permissions]
            return cls(
                network=_ascii(body["network"]),
                node=_ascii(body["node"]),
                application=_ascii(body["application"]),
                permissions=tuple(permissions),
                tenant=None if body["tenant"] is None else _ascii(body["tenant"]),
                issued_at_ms=_milliseconds(body["issued_at_ms"]),
                expires_at_ms=_milliseconds(body["expires_at_ms"]),
                serial=_ascii(body["serial"]),
                signature=signature,
                version=version,
            )
        except (ValueError, KeyError, TypeError, binascii.Error) as exc:
            raise ProtocolError("certificate is malformed") from exc


def _text(value: Any) -> str:
    if not isinstance(value, str):
        raise TypeError("expected string")
    return value


def _ascii(value: Any) -> str:
    if not isinstance(value, str) or not value.isascii():
        raise TypeError("expected ASCII string")
    return value


def _milliseconds(value: Any) -> int:
    if type(value) is not int or value < 0:
        raise TypeError("expected non-negative integer milliseconds")
    return value


def issue_certificate(
    *,
    network_seed: bytes,
    node: str,
    application: str,
    permissions: Sequence[str],
    tenant: str | None,
    ttl_seconds: float,
    now: float,
) -> Certificate:
    permissions = tuple(sorted(set(permissions)))
    if not permissions:
        raise NetworkConfigError("a certificate needs at least one permission")
    try:
        for name in permissions:
            validate_permission_name(name, "certificate permissions")
    except AccessError as error:
        raise NetworkConfigError(str(error)) from error
    if not application.isascii() or (tenant is not None and not tenant.isascii()):
        raise NetworkConfigError("certificate application and tenant must be ASCII")
    issued_at_ms = math.ceil(float(now) * 1000)
    unsigned = Certificate(
        network=public_id(network_seed),
        node=node,
        application=application,
        permissions=permissions,
        tenant=tenant,
        issued_at_ms=issued_at_ms,
        expires_at_ms=issued_at_ms + math.ceil(float(ttl_seconds) * 1000),
        serial=str(uuid.uuid4()),
        signature=b"",
    )
    signature = sign(network_seed, canonical_bytes(unsigned.body()))
    return Certificate(**{**unsigned.__dict__, "signature": signature})


def verify_certificate(
    cert: Certificate,
    *,
    network: str,
    now: float,
    max_clock_drift_seconds: float,
    revoked_nodes: frozenset[str],
    superseded_before: Mapping[str, float],
) -> None:
    if cert.version != CERTIFICATE_VERSION:
        raise MembershipError("certificate version is not supported")
    if cert.network != network:
        raise MembershipError("certificate belongs to another network")
    verify(network, canonical_bytes(cert.body()), cert.signature)
    if cert.expires_at <= now:
        raise MembershipError("certificate has expired")
    if cert.issued_at > now + max_clock_drift_seconds:
        raise MembershipError("certificate is issued in the future")
    if cert.node in revoked_nodes:
        raise PeerRevokedError("certificate is revoked")
    cutoff = superseded_before.get(cert.node)
    if cutoff is not None and cert.issued_at < cutoff:
        raise CertificateSupersededError("certificate is superseded: renew it with the admin")


def verify_certificate_signature(cert: Certificate, *, network: str) -> None:
    """Check only that ``network`` signed ``cert``: no expiry, clock, or revocation rule."""

    if cert.version != CERTIFICATE_VERSION:
        raise MembershipError("certificate version is not supported")
    if cert.network != network:
        raise MembershipError("certificate belongs to another network")
    verify(network, canonical_bytes(cert.body()), cert.signature)


def secret_digest(secret: bytes) -> str:
    return hashlib.sha256(secret).hexdigest()


@dataclass(frozen=True)
class InviteTicket:
    network: str
    admin: PeerAddress
    secret: bytes

    def encode(self) -> str:
        payload = canonical_bytes(
            {
                "network": self.network,
                "admin": self.admin.to_dict(),
                "secret": base64.urlsafe_b64encode(self.secret).rstrip(b"=").decode("ascii"),
            }
        )
        return TICKET_PREFIX + base64.urlsafe_b64encode(payload).rstrip(b"=").decode("ascii")

    @classmethod
    def decode(cls, text: str) -> "InviteTicket":
        if not isinstance(text, str) or not text.startswith(TICKET_PREFIX):
            raise ProtocolError("invite ticket has an unknown prefix")
        try:
            body = json.loads(_unb64(text[len(TICKET_PREFIX) :]))
            return cls(
                network=_text(body["network"]),
                admin=PeerAddress.from_dict(body["admin"]),
                secret=_unb64(_text(body["secret"])),
            )
        except (ValueError, KeyError, TypeError, binascii.Error, NetworkConfigError) as exc:
            raise ProtocolError("invite ticket is malformed") from exc


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


__all__ = [
    "Certificate",
    "InviteTicket",
    "canonical_bytes",
    "issue_certificate",
    "secret_digest",
    "verify_certificate",
    "verify_certificate_signature",
]
