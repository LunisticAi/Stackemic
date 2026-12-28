"""The transport that delivered a request to a policy."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any, Literal

RequestTransport = Literal["http", "websocket", "mcp", "cli", "peer", "in_process", "unknown"]


class InProcessTransportRequest:
    """Transport request of an in-process call that names its principal."""

    transport: RequestTransport = "in_process"

    def __init__(self, *, principal: Any, request_id: str) -> None:
        self.headers: dict[str, str] = {}
        self.request_id = request_id
        self.method = "IN_PROCESS"
        self.url = "in-process://stackemic"
        self.client = None
        self.state = SimpleNamespace(user=principal, request_id=request_id)


@dataclass(frozen=True)
class VerifiedIdentity:
    """Who an auth provider says the caller of this request is. It never holds the token."""

    issuer: str | None
    subject: str | None
    client_id: str | None
    scopes: tuple[str, ...] = ()
    claims: Mapping[str, Any] = field(default_factory=dict, repr=False)


def verified_identity(request: Any) -> VerifiedIdentity | None:
    """The identity that the auth provider of this transport verified, or ``None``."""

    identity = getattr(request, "verified_identity", None)
    return identity if isinstance(identity, VerifiedIdentity) else None


def request_transport(request: Any) -> RequestTransport:
    """Return the transport of the ``request`` that a policy callback receives.

    ``None`` is an in-process call, a durable job, or a network task: code of the
    application that arrived through no transport.
    """

    if request is None:
        return "in_process"
    declared = getattr(request, "transport", None)
    if isinstance(declared, str):
        return declared  # type: ignore[return-value]
    scope = getattr(request, "scope", None)
    kind = scope.get("type") if isinstance(scope, Mapping) else None
    if kind == "http":
        return "http"
    if kind == "websocket":
        return "websocket"
    return "unknown"


def carries_trusted_principal(request: Any) -> bool:
    """Return whether the transport itself proved the principal on ``request.state``.

    A node certificate proves a peer call, and the caller's own code names the
    principal of an in-process call. Neither carries a bearer credential to verify.
    """

    return request_transport(request) in ("peer", "in_process")


__all__ = [
    "InProcessTransportRequest",
    "RequestTransport",
    "VerifiedIdentity",
    "carries_trusted_principal",
    "request_transport",
    "verified_identity",
]
