"""The lease operations: the admin node decides, every other node asks."""

from __future__ import annotations

import asyncio
import re
from typing import TYPE_CHECKING, Any, Mapping

from stackemic.mesh import PeerUnauthorizedError, ProtocolError
from stackemic.mesh.lease_errors import LeaseRefused
from stackemic.mesh.leases import encode_metadata, validate_lease_name, validate_ttl
from stackemic.runtime.leases.authority import LeaseAuthority, TableLeaseStore
from stackemic.runtime.leases.policy import LeasePolicy

from . import membership
from .rpc import request

if TYPE_CHECKING:
    from .rpc import PeerSession
    from .runtime import NetworkRuntime

REQUEST_ID = re.compile(r"[0-9a-f]{32}")


def register_authority(runtime: "NetworkRuntime") -> None:
    """On the admin node, create the lease authority and serve the three lease operations."""

    if not membership.is_admin(runtime):
        return
    runtime.lease_authority = LeaseAuthority(
        TableLeaseStore(runtime),
        clock=lambda: runtime.lease_clock(),
        grace_seconds=runtime.config.lease_grace_seconds,
        policy=lease_policy(runtime),
    )

    def authority() -> LeaseAuthority:
        assert runtime.lease_authority is not None
        return runtime.lease_authority

    async def acquire(session: "PeerSession", body: dict[str, Any]) -> Mapping[str, Any]:
        holder, application, permissions = _caller(session)
        name = _name(body)
        ttl = _ttl(body)
        metadata = body.get("metadata", {})
        if not isinstance(metadata, dict):
            raise ProtocolError("metadata must be an object")
        request_id = _request_id(body)
        try:
            encode_metadata(metadata)
        except ValueError as error:
            raise ProtocolError(str(error)) from error
        try:
            record = await asyncio.to_thread(
                authority().acquire,
                application,
                name,
                holder,
                request_id,
                ttl,
                metadata,
                permissions=permissions,
            )
        except LeaseRefused as error:
            raise PeerUnauthorizedError(str(error)) from error
        if record is None:
            return {"lease": None}
        return {
            "lease": {
                "name": record.name,
                "token": record.token,
                "holder": record.holder,
                "ttl_seconds": record.ttl_seconds,
                "metadata": dict(record.metadata),
            }
        }

    async def renew(session: "PeerSession", body: dict[str, Any]) -> Mapping[str, Any]:
        holder, application, permissions = _caller(session)
        renewed = await asyncio.to_thread(
            authority().renew,
            application,
            _name(body),
            holder,
            _token(body),
            _request_id(body),
            permissions=permissions,
        )
        return {"renewed": renewed}

    async def release(session: "PeerSession", body: dict[str, Any]) -> Mapping[str, Any]:
        holder, application, _ = _caller(session)
        released = await asyncio.to_thread(
            authority().release, application, _name(body), holder, _token(body), _request_id(body)
        )
        return {"released": released}

    runtime.registry.register("leases.acquire", acquire)
    runtime.registry.register("leases.renew", renew)
    runtime.registry.register("leases.release", release)


async def call_authority(
    runtime: "NetworkRuntime", op: str, body: Mapping[str, Any], *, timeout: float
) -> dict[str, Any]:
    """Send one lease operation to the session of the node in ``admin.id``."""

    runtime.require_member("A network lease")
    session = await runtime.peers.connect(runtime.admin_id)
    return await request(
        session.connection, op, body, max_bytes=runtime.config.max_message_bytes, timeout=timeout
    )


def lease_policy(runtime: "NetworkRuntime") -> LeasePolicy:
    """``network.lease_permissions``, and the permission of each network task with a network scope that
    this node mounts: the lease of such a task is reserved for its permission."""

    tasks = getattr(runtime.app, "network_tasks", None)
    names = {
        entry.lease_name: (entry.permission,)
        for entry in (tasks.entries if tasks is not None else ())
        if entry.permission is not None and entry.scope == "network"
    }
    return LeasePolicy(names=names, prefixes=runtime.config.lease_permissions)


def _caller(session: "PeerSession") -> tuple[str, str, frozenset[str]]:
    certificate = session.certificate
    if certificate is None or session.application is None:
        raise ProtocolError("lease operations need a completed hello")
    if certificate.tenant is not None:
        raise PeerUnauthorizedError("a tenant node cannot hold a lease")
    return session.node_id, session.application, frozenset(certificate.permissions)


def _name(body: Mapping[str, Any]) -> str:
    try:
        return validate_lease_name(body.get("name"))  # type: ignore[arg-type]
    except ValueError as error:
        raise ProtocolError(str(error)) from error


def _ttl(body: Mapping[str, Any]) -> float:
    try:
        return validate_ttl(body.get("ttl_seconds"))  # type: ignore[arg-type]
    except ValueError as error:
        raise ProtocolError(str(error)) from error


def _token(body: Mapping[str, Any]) -> int:
    token = body.get("token")
    if isinstance(token, bool) or not isinstance(token, int) or token < 1:
        raise ProtocolError("token must be a positive integer")
    return token


def _request_id(body: Mapping[str, Any]) -> str:
    request_id = body.get("request_id")
    if not isinstance(request_id, str) or REQUEST_ID.fullmatch(request_id) is None:
        raise ProtocolError("request_id must be 32 lowercase hex characters")
    return request_id


__all__ = ["call_authority", "lease_policy", "register_authority"]
