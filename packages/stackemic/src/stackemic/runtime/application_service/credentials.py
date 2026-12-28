"""Credentials that the running runtime issues for one MCP server."""

from __future__ import annotations

import asyncio
import inspect
from datetime import timedelta
from typing import Any

from stackemic.adapters.sdk import ApplicationInvocationContext, CredentialIssuer
from stackemic.core.session import Session
from stackemic.runtime.services.sessions.leases import (
    close_async_session_lease,
    close_sync_session_lease,
    open_async_session_lease,
    open_sync_session_lease,
)
from stackemic.security.redaction import credential_values_from_headers

_ASYNC_SESSIONS = (
    "The application uses asynchronous sessions: give the server an async credential function."
)


class UnknownServer(LookupError):
    """The application has no server with this name."""


class CredentialUnavailable(RuntimeError):
    """The application has no function that can issue a credential for this server."""


def _own_issuer(instance: Any, server: str) -> CredentialIssuer | None:
    """The ``credential=`` function of ``server``. ``UnknownServer``: no such server."""
    mounts = [
        mount
        for output in dict(getattr(instance, "outputs", {}) or {}).values()
        for mount in tuple(getattr(output, "runtime_mounts", ()) or ())
        if dict(mount.metadata).get("server") == server
    ]
    if not mounts:
        raise UnknownServer(f"The server '{server}' does not exist.")
    issuer: CredentialIssuer | None = mounts[0].credential
    return issuer


def _auth_runtime(instance: Any) -> Any:
    runtime = getattr(instance, "_auth_runtime", None)
    if runtime is None:
        scoped = tuple(dict(getattr(instance, "_auth_runtimes", {}) or {}).values())
        runtime = scoped[0] if len(scoped) == 1 else None
    return runtime


def credential_lifetime(instance: Any, server: str) -> timedelta | None:
    """How long a credential of ``server`` lasts; ``None`` when only its function knows."""
    if _own_issuer(instance, server) is not None:
        return None
    return getattr(_auth_runtime(instance), "AGENT_CREDENTIAL_LIFETIME", None)


def _issuer(instance: Any, server: str) -> CredentialIssuer:
    own = _own_issuer(instance, server)
    if own is not None:
        return own
    issue: CredentialIssuer | None = getattr(_auth_runtime(instance), "issue_headers", None)
    if not callable(issue):
        raise CredentialUnavailable(
            f"The application has no authentication provider that can issue a credential for "
            f"the server '{server}'."
        )
    return issue


def _issue_sync(instance: Any, issuer: CredentialIssuer, account: str | None) -> Any:
    factory = instance.session_factory
    if factory is None:
        return issuer(account)
    try:
        lease = open_sync_session_lease(factory)
    except TypeError as exc:
        raise CredentialUnavailable(_ASYNC_SESSIONS) from exc
    if inspect.iscoroutinefunction(getattr(lease.db, "close", None)):
        raise CredentialUnavailable(_ASYNC_SESSIONS)
    try:
        with Session.use(lease.db):
            return issuer(account)
    finally:
        close_sync_session_lease(lease)


async def _issue_async(instance: Any, issuer: CredentialIssuer, account: str | None) -> Any:
    factory = instance.session_factory
    if factory is None:
        return await issuer(account)  # type: ignore[misc]
    lease = await open_async_session_lease(factory)
    try:
        with Session.use(lease.db):
            return await issuer(account)  # type: ignore[misc]
    finally:
        await close_async_session_lease(lease)


async def issue_credential_headers(
    instance: Any, server: str, account: str | None
) -> dict[str, str]:
    """The credential headers of ``server`` for ``account``. ``UnknownServer``: no such server."""
    issuer = _issuer(instance, server)
    if inspect.iscoroutinefunction(issuer):
        headers = await _issue_async(instance, issuer, account)
    else:
        headers = await asyncio.to_thread(_issue_sync, instance, issuer, account)
    context = ApplicationInvocationContext(headers=headers, provenance="installed-mcp")
    if not credential_values_from_headers(context.headers):
        raise ValueError(f"The issuer of the server '{server}' returned no credential header.")
    return dict(context.headers)
