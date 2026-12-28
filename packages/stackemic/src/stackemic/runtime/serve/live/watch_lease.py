"""The lease that lets one node deliver the events of a ``Folder(scope="network")``."""

from __future__ import annotations

import hashlib
import logging
from typing import Any

from stackemic.mesh.lease_errors import LeaseLost, LeaseRefused, LeaseUnavailable

_logger = logging.getLogger(__name__)


def watch_lease_name(identity: str) -> str:
    """A lease name for a watcher identity. It fits ``^[a-z0-9][a-z0-9._-]{0,62}$``."""
    return f"watch.{hashlib.sha256(identity.encode()).hexdigest()[:32]}"


def require_network_scope(app: Any) -> None:
    """Raise ValueError unless the application can take network leases."""
    message = "Folder(scope='network') needs network=Network(...) on Stackemic."
    leases = getattr(app, "leases", None)
    if leases is None:
        raise ValueError(message)
    try:
        leases._scope("network")
    except RuntimeError as error:
        raise ValueError(message) from error


class WatchLease:
    """Acquire and renew one watcher lease from the delivery thread; deliver only while held."""

    def __init__(self, app: Any, identity: str) -> None:
        self._app = app
        self.name = watch_lease_name(identity)
        self.lease: Any = None

    def holds(self) -> bool:
        managed = self._app._managed_execution
        leases = self._app.leases
        try:
            if self.lease is None:
                self.lease = managed._portal_call(leases.acquire, self.name, network="network")
            else:
                managed._portal_call(leases.renew, self.lease)
        except LeaseLost:
            self.lease = None
        except LeaseUnavailable:
            if self.lease is not None and not self.lease.valid():
                self.lease = None
        except LeaseRefused as error:
            self.lease = None
            _logger.warning("Folder watcher %s cannot take its lease: %s", self.name, error)
        return self.lease is not None

    def release(self) -> None:
        lease, self.lease = self.lease, None
        if lease is None:
            return
        try:
            self._app._managed_execution._portal_call(self._app.leases.release, lease)
        except Exception:
            _logger.debug("Folder watcher lease %s was not released", self.name, exc_info=True)


__all__ = ["WatchLease", "require_network_scope", "watch_lease_name"]
