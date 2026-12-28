from __future__ import annotations


class NetworkError(Exception):
    """Base class for node network errors. Every subclass has a stable ``code``."""

    code = "network_error"


class NetworkConfigError(NetworkError, ValueError):
    code = "network_config_invalid"


class AdvertisementTooLargeError(NetworkConfigError):
    """The advertised values of this node are larger than a member record can hold."""

    code = "advertisement_too_large"


class MembershipError(NetworkError, PermissionError):
    code = "membership_invalid"


class PeerRevokedError(MembershipError):
    """The network admin revoked this node or its certificate.

    A peer refuses the hello, a join, or a renewal of a revoked node with this code, so the
    refused node can tell a revocation from peers that are offline.
    """

    code = "peer_revoked"


class CertificateSupersededError(MembershipError):
    """The admin changed the roles of this node after it issued this certificate.

    The node renews its certificate with the admin to get its current permissions.
    """

    code = "certificate_superseded"


class PeerUnauthorizedError(NetworkError, PermissionError):
    code = "peer_unauthorized"


class PeerUnavailableError(NetworkError):
    code = "peer_unavailable"


class ProtocolError(NetworkError):
    code = "protocol_invalid"


class PeerCallError(NetworkError):
    """Error answered by a remote peer; carries the remote code, message, and status."""

    def __init__(self, code: str, message: str, status: int) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


class PeerStreamClosed(NetworkError):
    """A peer stream ended: a close frame, a reset, a stop, or an end without a close frame."""

    code = "peer_stream_closed"

    def __init__(self, close_code: int, reason: str = "") -> None:
        super().__init__(f"peer stream closed ({close_code}): {reason}")
        self.close_code = close_code
        self.reason = reason


class NotOwnerError(NetworkError, PermissionError):
    code = "replica_not_owner"


class ReplicationWriteForbidden(NetworkError, PermissionError):
    code = "replica_write_forbidden"


class ClockDriftError(NetworkError):
    code = "clock_drift"


class BlobNotFoundError(NetworkError):
    code = "blob_not_found"


class BlobIntegrityError(NetworkError):
    code = "blob_integrity_failed"


class BlobTooLargeError(NetworkError, ValueError):
    code = "blob_too_large"


class NetworkTransactionError(NetworkError, RuntimeError):
    code = "network_transaction_open"


class NetworkNotRunningError(NetworkError, RuntimeError):
    """The node network does not run in this process, for example in a CLI worker."""

    code = "network_not_running"


class OwnerUnknownError(NetworkError, LookupError):
    """No node is known to own the replicated row."""

    code = "replica_owner_unknown"


__all__ = [
    "BlobIntegrityError",
    "BlobNotFoundError",
    "BlobTooLargeError",
    "ClockDriftError",
    "MembershipError",
    "NetworkConfigError",
    "NetworkError",
    "NetworkNotRunningError",
    "NetworkTransactionError",
    "NotOwnerError",
    "OwnerUnknownError",
    "PeerRevokedError",
    "PeerCallError",
    "PeerStreamClosed",
    "PeerUnauthorizedError",
    "PeerUnavailableError",
    "ProtocolError",
    "ReplicationWriteForbidden",
]
