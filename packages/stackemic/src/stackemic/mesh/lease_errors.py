"""Lease errors."""

from __future__ import annotations

__all__ = ["LeaseError", "LeaseLost", "LeaseRefused", "LeaseUnavailable"]


class LeaseError(Exception):
    """Base class of lease errors."""

    code = "lease_error"


class LeaseLost(LeaseError):
    """The holder lost the lease and must stop."""

    code = "lease_lost"


class LeaseUnavailable(LeaseError):
    """The lease authority cannot be reached."""

    code = "lease_unavailable"


class LeaseRefused(LeaseError, PermissionError):
    """The authority never gives this lease to this node: a tenant node, or a node without a
    role that the lease name needs. Retrying does not help."""

    code = "lease_refused"
