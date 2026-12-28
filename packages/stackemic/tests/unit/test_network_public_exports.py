from __future__ import annotations

import dataclasses
import subprocess
import sys

import pytest
import stackemic
import stackemic.mesh as network

ROOT_NAMES = ("Network", "NodeView", "Service")
NETWORK_NAMES = (
    "Network",
    "NetworkContribution",
    "NodeView",
    "LightMemberView",
    "LightSessionView",
    "MemberStatus",
    "PeerPrincipal",
    "Service",
    "create_node_key",
    "import_node_key",
    "read_node_id",
    "PeerAddress",
    "Certificate",
    "InviteTicket",
    "LocalNetwork",
    "LocalTransport",
    "PeerTransportProvider",
    "PeerEndpoint",
    "PeerConnection",
    "PeerStream",
    "is_peer_transport_provider",
    "NetworkError",
    "NetworkTransactionError",
    "AdvertisementTooLargeError",
    "NetworkConfigError",
    "MembershipError",
    "PeerUnauthorizedError",
    "PeerUnavailableError",
    "ProtocolError",
    "PeerCallError",
    "NotOwnerError",
    "ReplicationWriteForbidden",
    "ClockDriftError",
    "BlobRef",
    "BlobRefType",
    "BlobNotFoundError",
    "BlobIntegrityError",
    "BlobTooLargeError",
    "BlobCollection",
    "CollectionEntry",
    "PeerChannel",
    "PeerEvent",
    "PeerMessage",
    "PeerStreamClosed",
    "JobAdmission",
    "JobOffer",
    "NodeCapacity",
    "NodeResources",
    "ResourceSample",
    "GraphicsCard",
    "CardReader",
    "CapacityRefusal",
    "Placement",
    "RoutingStrategy",
    "first_free",
    "most_room",
    "calm_only",
    "origin_first",
    "ReleaseOutcome",
    "OwnerUnknownError",
    "NetworkNotRunningError",
    "CertificateSupersededError",
    "PeerRevokedError",
    "MembershipState",
    "QuarantineSummary",
    "QuarantinedChange",
    "ReleaseRelation",
    "ReplicationEvent",
    "network_schema_tables",
    "NetworkMode",
    "DataScope",
    "DEFAULT_QUEUE",
)


@pytest.mark.parametrize("name", ROOT_NAMES)
def test_root_exports(name: str) -> None:
    assert getattr(stackemic, name) is getattr(network, name)
    assert name in stackemic.__all__


@pytest.mark.parametrize("name", NETWORK_NAMES)
def test_network_exports(name: str) -> None:
    assert hasattr(network, name)
    assert name in network.__all__


def test_network_all_has_no_extra_names() -> None:
    assert set(network.__all__) == set(NETWORK_NAMES) | {
        "ReplicationPolicy",
    }


@pytest.mark.parametrize("name", ["Role", "ROLES", "DEFAULT_DATA_ROLES"])
def test_the_fixed_role_names_are_gone(name: str) -> None:
    assert not hasattr(network, name)


def test_importing_stackemic_does_not_import_cryptography_or_iroh() -> None:
    code = (
        "import sys, stackemic; "
        "from stackemic import Network, NodeView; "
        "import stackemic.mesh; "
        "bad = [m for m in ('cryptography', 'iroh') if m in sys.modules]; "
        "sys.exit(1 if bad else 0)"
    )
    completed = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True)
    assert completed.returncode == 0, completed.stderr


def test_job_move_exports() -> None:
    from stackemic.runtime import jobs
    from stackemic.runtime.jobs import context

    assert stackemic.JobMove is jobs.JobMove is context.JobMove
    assert "JobMove" in stackemic.__all__ and "JobMove" in jobs.__all__
    assert [field.name for field in dataclasses.fields(context.JobMove)] == ["moved", "status"]
    assert context.JobMove.__dataclass_params__.frozen
