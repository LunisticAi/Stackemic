"""The lease client behind ``app.leases``: scope choice, transport, renewal, and ``hold``."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator, Callable, Mapping

from stackemic.mesh import MembershipError, PeerCallError, PeerUnavailableError, ProtocolError
from stackemic.mesh.lease_errors import LeaseLost, LeaseRefused, LeaseUnavailable
from stackemic.mesh.leases import (
    DEFAULT_TTL_SECONDS,
    Lease,
    LeaseRecord,
    LeaseScope,
    LeaseView,
    encode_metadata,
    new_request_id,
    validate_lease_name,
    validate_ttl,
)
from stackemic.runtime.leases.clock import boot_clock

from .authority import LeaseAuthority, MemoryLeaseStore, TableLeaseStore

__all__ = ["LeaseClient"]

logger = logging.getLogger("stackemic.leases")

_LOCAL_APPLICATION = ""


def _granted(record: LeaseRecord | None) -> dict[str, Any]:
    """The answer of ``leases.acquire`` for an authority record."""
    return {"lease": None if record is None else {"token": record.token}}


class LeaseClient:
    """Acquire, renew, release, and read leases of one application."""

    def __init__(self, app: Any) -> None:
        self._app = app
        self._local = LeaseAuthority(MemoryLeaseStore(), clock=self.clock, grace_seconds=0.0)
        self._unavailable: set[LeaseScope] = set()

    def clock(self) -> float:
        network = self._network()
        return network.lease_clock() if network is not None else boot_clock()

    def _network(self) -> Any:
        return getattr(self._app, "network", None)

    def _holder(self) -> str:
        network = self._network()
        return network.node_id if network is not None else "local"

    def _scope(self, network: LeaseScope | None) -> LeaseScope:
        runtime = self._network()
        if network is None:
            return (
                "network" if runtime is not None and runtime.config.scope == "network" else "local"
            )
        if network == "network" and runtime is None:
            raise RuntimeError("Network leases need network=Network(...) on Stackemic.")
        if network not in ("local", "network"):
            raise ValueError(f"Lease scope must be 'local' or 'network', got {network!r}.")
        return network

    async def acquire(
        self,
        name: str,
        *,
        ttl_seconds: float = DEFAULT_TTL_SECONDS,
        metadata: Mapping[str, Any] | None = None,
        network: LeaseScope | None = None,
    ) -> Lease | None:
        """Take the lease, or return ``None`` while another holder has it. Raise ``LeaseRefused``
        when the authority never gives it to this node."""
        validate_lease_name(name)
        ttl = validate_ttl(ttl_seconds)
        encode_metadata(metadata)
        scope = self._scope(network)
        request_id = new_request_id()
        sent = self.clock()
        record = await self._acquire_call(scope, name, ttl, dict(metadata or {}), request_id)
        if record is None:
            return None
        lease = Lease(
            name=name,
            token=record["token"],
            holder=self._holder(),
            ttl_seconds=ttl,
            metadata=dict(metadata or {}),
            scope=scope,
            request_id=request_id,
            lost=asyncio.Event(),
            _deadline=sent + ttl,
            _clock=self.clock,
        )
        logger.info("lease acquired", extra={"lease": name, "token": lease.token, "scope": scope})
        return lease

    async def renew(self, lease: Lease) -> Lease:
        """Extend the lease. Raise ``LeaseLost`` when it is lost, ``LeaseUnavailable`` when the
        authority cannot be reached (the deadline stays as it is)."""
        if not lease.valid():
            self._mark_lost(lease)
            raise LeaseLost(f"lease {lease.name!r} (token {lease.token}) is lost")
        sent = self.clock()
        renewed = await self._renew_call(lease)
        if not renewed:
            self._mark_lost(lease)
            raise LeaseLost(f"lease {lease.name!r} (token {lease.token}) is lost")
        lease._deadline = sent + lease.ttl_seconds
        return lease

    async def release(self, lease: Lease) -> None:
        """Give the lease back. An unreachable authority is logged, not raised."""
        # The deadline decides, not ``lost``: a holder that stops its work sets ``lost`` first.
        held = lease._clock() < lease._deadline
        lease.lost.set()
        if not held:
            return
        try:
            await self._release_call(lease)
        except LeaseUnavailable:
            logger.warning(
                "lease release failed: authority unavailable",
                extra={"lease": lease.name, "token": lease.token},
            )
            return
        logger.info("lease released", extra={"lease": lease.name, "token": lease.token})

    async def keep(self, lease: Lease) -> None:
        """Renew the lease every third of its ttl until it is lost."""
        while not lease.lost.is_set():
            remaining = lease._deadline - lease._clock()
            if remaining <= 0:
                self._mark_lost(lease)
                return
            await asyncio.sleep(min(lease.ttl_seconds / 3, remaining))
            if not lease.valid():
                self._mark_lost(lease)
                return
            try:
                await self.renew(lease)
            except LeaseLost:
                return
            except LeaseUnavailable:
                continue

    @asynccontextmanager
    async def hold(
        self,
        name: str,
        *,
        ttl_seconds: float = DEFAULT_TTL_SECONDS,
        metadata: Mapping[str, Any] | None = None,
        network: LeaseScope | None = None,
    ) -> AsyncIterator[Lease]:
        """Wait for the lease, keep it renewed, and release it on exit. A refusal is raised at once."""
        ttl = validate_ttl(ttl_seconds)
        while True:
            try:
                lease = await self.acquire(
                    name, ttl_seconds=ttl, metadata=metadata, network=network
                )
            except LeaseUnavailable:
                lease = None
            if lease is not None:
                break
            await asyncio.sleep(ttl / 3)
        keeper = asyncio.create_task(self.keep(lease), name=f"stackemic-lease-keep-{name}")
        try:
            yield lease
        finally:
            keeper.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await keeper
            await self.release(lease)

    def get(self, name: str, *, network: LeaseScope | None = None) -> LeaseView | None:
        validate_lease_name(name)
        scope = self._scope(network)
        if scope == "local":
            record = self._local.get(_LOCAL_APPLICATION, name)
            return record.view() if record is not None else None
        return self._get_network(name)

    def list(self, prefix: str = "", *, network: LeaseScope | None = None) -> tuple[LeaseView, ...]:
        scope = self._scope(network)
        if scope == "local":
            return tuple(r.view() for r in self._local.list(_LOCAL_APPLICATION, prefix))
        return self._list_network(prefix)

    def _mark_lost(self, lease: Lease) -> None:
        if not lease.lost.is_set():
            lease.lost.set()
            logger.warning("lease lost", extra={"lease": lease.name, "token": lease.token})

    def _note_reachable(self, scope: LeaseScope) -> None:
        self._unavailable.discard(scope)

    def _note_unreachable(self, scope: LeaseScope, error: Exception) -> None:
        if scope not in self._unavailable:
            self._unavailable.add(scope)
            logger.warning("lease authority unavailable: %s", error)

    async def _acquire_call(
        self, scope: LeaseScope, name: str, ttl: float, metadata: dict[str, Any], request_id: str
    ) -> dict[str, Any] | None:
        if scope == "local":
            record = self._local.acquire(
                _LOCAL_APPLICATION, name, self._holder(), request_id, ttl, metadata
            )
            return None if record is None else {"token": record.token}
        network = self._network()
        answer = await self._network_call(
            "leases.acquire",
            {"name": name, "ttl_seconds": ttl, "metadata": metadata, "request_id": request_id},
            ttl,
            lambda authority: _granted(
                authority.acquire(
                    network.application,
                    name,
                    network.node_id,
                    request_id,
                    ttl,
                    metadata,
                    permissions=network.permissions,
                )
            ),
        )
        granted = answer["lease"]
        return None if granted is None else {"token": int(granted["token"])}

    async def _renew_call(self, lease: Lease) -> bool:
        if lease.scope == "local":
            return self._local.renew(
                _LOCAL_APPLICATION, lease.name, lease.holder, lease.token, lease.request_id
            )
        network = self._network()
        answer = await self._network_call(
            "leases.renew",
            {"name": lease.name, "token": lease.token, "request_id": lease.request_id},
            lease.ttl_seconds,
            lambda authority: {
                "renewed": authority.renew(
                    network.application,
                    lease.name,
                    lease.holder,
                    lease.token,
                    lease.request_id,
                    permissions=network.permissions,
                )
            },
            lease=lease,
        )
        return bool(answer["renewed"])

    async def _release_call(self, lease: Lease) -> bool:
        if lease.scope == "local":
            return self._local.release(
                _LOCAL_APPLICATION, lease.name, lease.holder, lease.token, lease.request_id
            )
        network = self._network()
        answer = await self._network_call(
            "leases.release",
            {"name": lease.name, "token": lease.token, "request_id": lease.request_id},
            lease.ttl_seconds,
            lambda authority: {
                "released": authority.release(
                    network.application, lease.name, lease.holder, lease.token, lease.request_id
                )
            },
            lease=lease,
        )
        return bool(answer["released"])

    async def _network_call(
        self,
        op: str,
        body: dict[str, Any],
        ttl: float,
        direct: Callable[[LeaseAuthority], dict[str, Any]],
        *,
        lease: Lease | None = None,
    ) -> dict[str, Any]:
        """Ask the authority: in a thread on the admin node, over the wire on every other node.

        The call is bounded by a third of the ttl, so a renewal that does not answer in time
        leaves room for two more tries before the holder deadline. A call for a held lease also
        ends at the holder deadline, so the holder never waits for an answer past it.
        """
        from stackemic.runtime.network.leases import call_authority

        network = self._network()
        timeout = min(network.config.rpc_timeout_seconds, ttl / 3)
        if lease is not None:
            timeout = max(0.0, min(timeout, lease._deadline - lease._clock()))
        authority = network.lease_authority
        try:
            if timeout <= 0:
                # The holder deadline passed: the authority must not see this call at all.
                raise asyncio.TimeoutError
            # The bound covers the connection to the admin node as well as the request.
            async with asyncio.timeout(timeout):
                if authority is not None:
                    answer = await asyncio.to_thread(direct, authority)
                else:
                    answer = await call_authority(network, op, body, timeout=timeout)
        except (
            PeerUnavailableError,
            MembershipError,
            PeerCallError,
            ProtocolError,
            asyncio.TimeoutError,
        ) as error:
            if isinstance(error, PeerCallError) and error.status == 403:
                # The authority answered: it never gives this lease to this node.
                self._note_reachable("network")
                raise LeaseRefused(error.message) from error
            self._note_unreachable("network", error)
            raise LeaseUnavailable(f"lease authority unavailable: {error}") from error
        self._note_reachable("network")
        return answer

    def _get_network(self, name: str) -> LeaseView | None:
        network = self._network()
        record = TableLeaseStore(network).read(network.application, name)
        return record.view() if record is not None else None

    def _list_network(self, prefix: str) -> tuple[LeaseView, ...]:
        network = self._network()
        return tuple(
            record.view() for record in TableLeaseStore(network).list(network.application, prefix)
        )
