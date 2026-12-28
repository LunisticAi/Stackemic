from __future__ import annotations

from dataclasses import FrozenInstanceError

import pytest
from stackemic.access import Access
from stackemic.mesh import Network, NetworkConfigError, PeerAddress, Service
from stackemic.mesh.config import validate_network_access
from stackemic.mesh.transport import is_peer_transport_provider

NODE = "a" * 64


class FakeTransport:
    name = "fake"

    async def bind(self, *, secret_key, alpns):  # pragma: no cover - never bound here
        raise NotImplementedError


class Items:
    __tablename__ = "items"


class Layouts:
    __tablename__ = "layouts"


class Plain:
    pass


class VectorItems:
    __tablename__ = "vector_items"

    @classmethod
    def get_vector_spec(cls):  # pragma: no cover - never called
        return None


class Framework:
    __tablename__ = "_stackemic_x"


def _endpoint():  # pragma: no cover - never called
    return None


def make(**overrides):
    values = {"transport": FakeTransport(), "roles": ("runner",)}
    values.update(overrides)
    return Network(**values)


def test_defaults_and_role_sorting():
    network = make(roles=("runner", "admin", "client"))
    assert network.roles == ("admin", "client", "runner")
    assert network.queues == ()
    assert network.heartbeat_interval_seconds == 2.0
    assert network.suspect_after_missed_heartbeats == 3
    assert network.dead_after_seconds == 30.0
    assert network.claim_lease_seconds == 60.0
    assert network.sync_batch_size == 500
    assert network.max_message_bytes == 4 * 1024 * 1024
    assert network.key_dir is None
    assert network.blob_dir is None
    assert network.max_blob_bytes == 1_073_741_824
    with pytest.raises(FrozenInstanceError):
        network.roles = ()  # type: ignore[misc]


@pytest.mark.parametrize(
    "overrides",
    [
        {"roles": ()},
        {"roles": ("runner", "runner")},
        {"roles": ("Not A Name",)},
        {"queues": ("Bad",), "roles": ("runner",)},
        {"queues": ("node:abc",), "roles": ("runner",)},
        {"queues": ("-x",), "roles": ("runner",)},
        {"queues": ("jobs",), "roles": ("client",)},
        {"expose": ("",)},
        {"expose": ("Runner.status",)},
        {"expose": (3,)},
        {"scopes": {"items": "owner"}},
        {"scopes": {Plain: "owner"}},
        {"scopes": {Framework: "owner"}},
        {"scopes": {Items: "everyone"}},
        {"scopes": {VectorItems: "owner"}},
        {"scopes": {_endpoint: "bad name!"}},
        {"scope": "shared"},
        {"queues": ("local",), "roles": ("runner",)},
        {"advertised_keys": ("a", "a")},
        {"advertised_keys": ("",)},
        {"advertised_keys": ("x" * 65,)},
        {"heartbeat_interval_seconds": 0},
        {"dead_after_seconds": -1},
        {"suspect_after_missed_heartbeats": 0},
        {"sync_batch_size": 0},
        {"sync_batch_size": 10001},
        {"max_message_bytes": 1024},
        {"max_message_bytes": 67108865},
        {"max_blob_bytes": 0},
        {"max_blob_bytes": -1},
        {"max_blob_bytes": True},
        {"max_blob_bytes": 1.5},
        {"max_blob_bytes": 1_099_511_627_777},
        {"renew_before_seconds": 30 * 24 * 3600.0},
        {"dead_after_seconds": 6.0},
        {"claim_lease_seconds": 5.0},
        {"transport": object()},
    ],
)
def test_rejections(overrides):
    with pytest.raises(NetworkConfigError):
        make(**overrides)


def test_role_certificate_ttl_must_exceed_renew_before():
    network = make(renew_before_seconds=100.0, role_certificate_ttl_seconds={"viewer": 101.0})
    assert network.role_certificate_ttl_seconds == {"viewer": 101.0}
    with pytest.raises(NetworkConfigError, match="must exceed renew_before_seconds"):
        make(renew_before_seconds=100.0, role_certificate_ttl_seconds={"viewer": 100.0})
    with pytest.raises(NetworkConfigError):
        make(role_certificate_ttl_seconds={"Bad Name": 10 * 24 * 3600.0})
    with pytest.raises(FrozenInstanceError):
        network.role_certificate_ttl_seconds = {}
    with pytest.raises(TypeError):
        network.role_certificate_ttl_seconds["viewer"] = 1.0


@pytest.mark.parametrize("value", [1, 1_099_511_627_776])
def test_max_blob_bytes_bounds_are_accepted(value):
    assert make(max_blob_bytes=value).max_blob_bytes == value


def test_queues_are_accepted_with_job_and_claim_permissions():
    network = make(
        queues=("runner", "gpu.1-a"),
        job_permissions=("client",),
        claim_permissions=("runner",),
    )
    assert network.queues == ("runner", "gpu.1-a")
    assert network.job_permissions == ("client",)


def test_queues_need_job_permissions():
    with pytest.raises(NetworkConfigError, match="network.queues needs job_permissions"):
        make(queues=("runner",), claim_permissions=("runner",))


def test_queues_need_claim_permissions():
    with pytest.raises(NetworkConfigError, match="network.queues needs claim_permissions"):
        make(queues=("runner",), job_permissions=("client",))


def test_job_permissions_are_sorted_and_checked():
    assert make(job_permissions=("runner", "client")).job_permissions == ("client", "runner")
    with pytest.raises(NetworkConfigError, match="network.job_permissions contains an invalid"):
        make(job_permissions=("No Body",))


def test_data_permissions_default_to_admin():
    assert make().data_permissions == ("admin",)


def test_data_permissions_are_sorted_and_checked():
    assert make(data_permissions=("runner", "client", "admin")).data_permissions == (
        "admin",
        "client",
        "runner",
    )
    with pytest.raises(NetworkConfigError, match="network.data_permissions contains an invalid"):
        make(data_permissions=("No Body",))
    with pytest.raises(NetworkConfigError, match="network.data_permissions must be a non-empty"):
        make(data_permissions=())


def test_expose_and_scopes_are_frozen():
    network = make(
        expose=[_endpoint],
        scopes={Items: "owner", Layouts: "multi_writer"},
    )
    with pytest.raises(TypeError):
        network.expose[0] = _endpoint  # type: ignore[index]
    with pytest.raises(TypeError):
        network.scopes[Plain] = "owner"  # type: ignore[index]
    assert network.expose == (_endpoint,)


def test_transport_protocol_check():
    assert is_peer_transport_provider(FakeTransport())
    assert not is_peer_transport_provider(object())


def test_peer_address_round_trip():
    address = PeerAddress(NODE, "https://relay.example.com", ("1.2.3.4:5",))
    assert PeerAddress.from_dict(address.to_dict()) == address


@pytest.mark.parametrize("node_id", ["", "A" * 64, "g" * 64, "a" * 63, "a" * 65])
def test_peer_address_rejects_bad_node_id(node_id):
    with pytest.raises(NetworkConfigError):
        PeerAddress(node_id, None, ())
    with pytest.raises(NetworkConfigError):
        PeerAddress.from_dict({"node_id": node_id, "relay_url": None, "direct_addresses": []})


@pytest.mark.parametrize(
    "value",
    [
        {"node_id": "a" * 64, "relay_url": None, "direct_addresses": "10.0.0.1:1"},
        {"node_id": "a" * 64, "relay_url": None, "direct_addresses": ["10.0.0.1:1"] * 33},
        {"node_id": "a" * 64, "relay_url": None, "direct_addresses": ["1" * 257]},
        {"node_id": "a" * 64, "relay_url": "https://" + "r" * 2048, "direct_addresses": []},
    ],
)
def test_peer_address_from_a_peer_is_bounded(value):
    """Addresses come from peers (hello, heartbeat, join answer) and are stored and dialed."""

    with pytest.raises(NetworkConfigError):
        PeerAddress.from_dict(value)


def test_an_address_with_a_file_scheme_is_refused():
    with pytest.raises(NetworkConfigError):
        PeerAddress.from_dict(
            {"node_id": "a" * 64, "relay_url": "file:///etc/passwd", "direct_addresses": []}
        )


@pytest.mark.parametrize(
    "direct",
    ["example.com:80", "10.0.0.1", "10.0.0.1:0", "10.0.0.1:65536", "10.0.0.1:x", ":80"],
)
def test_a_direct_address_must_be_ip_and_port(direct):
    with pytest.raises(NetworkConfigError):
        PeerAddress.from_dict(
            {"node_id": "a" * 64, "relay_url": None, "direct_addresses": [direct]}
        )


@pytest.mark.parametrize("direct", ["10.0.0.1:1", "[::1]:9"])
def test_a_direct_address_that_is_ip_and_port_is_accepted(direct):
    address = PeerAddress.from_dict(
        {"node_id": "a" * 64, "relay_url": None, "direct_addresses": [direct]}
    )
    assert address.direct_addresses == (direct,)


def test_stream_idle_timeout_must_be_positive_or_none():
    assert make().stream_idle_timeout_seconds is None
    assert make(stream_idle_timeout_seconds=0.5).stream_idle_timeout_seconds == 0.5
    for value in (0, -1.0):
        with pytest.raises(NetworkConfigError):
            make(stream_idle_timeout_seconds=value)


def test_blob_store_max_bytes_must_be_a_positive_integer_or_none():
    assert make().blob_store_max_bytes is None
    assert make(blob_store_max_bytes=1).blob_store_max_bytes == 1
    for value in (0, -1, True, 1.5, "10"):
        with pytest.raises(NetworkConfigError, match="blob_store_max_bytes"):
            make(blob_store_max_bytes=value)
    assert make().blob_gc_interval_seconds == 600.0
    with pytest.raises(NetworkConfigError, match="blob_gc_interval_seconds"):
        make(blob_gc_interval_seconds=0)


def test_blob_fetch_peers_must_be_an_integer_from_one_to_sixteen():
    assert make().blob_fetch_peers == 4
    assert make(blob_fetch_peers=1).blob_fetch_peers == 1
    assert make(blob_fetch_peers=16).blob_fetch_peers == 16
    for value in (0, 17, True, 2.0):
        with pytest.raises(NetworkConfigError, match="blob_fetch_peers"):
            make(blob_fetch_peers=value)


@pytest.mark.parametrize(
    "target", ["10.0.0.1:80", "example.com:80", "127.0.0.1", "127.0.0.1:0", "127.0.0.1:70000"]
)
def test_a_service_needs_a_loopback_target(target):
    with pytest.raises(NetworkConfigError):
        Service(target=target, permissions=("client",))


@pytest.mark.parametrize(
    ("target", "host", "port"),
    [
        ("127.0.0.1:80", "127.0.0.1", 80),
        ("localhost:8080", "localhost", 8080),
        ("[::1]:9", "::1", 9),
    ],
)
def test_a_service_accepts_ipv4_localhost_and_ipv6_loopback(target, host, port):
    service = Service(target=target, permissions=("client", "admin"))
    assert (service.host, service.port) == (host, port)
    assert service.permissions == ("admin", "client")
    assert service.tenants == ()


def test_a_service_name_follows_the_queue_pattern():
    service = Service(target="127.0.0.1:80", permissions=("client",))
    assert make(services={"code-server": service}).services["code-server"] is service
    for name in ("Bad Name", "node:" + "a" * 64, ""):
        with pytest.raises(NetworkConfigError):
            make(services={name: service})
    with pytest.raises(NetworkConfigError):
        make(services={"ok": "127.0.0.1:80"})
    with pytest.raises(TypeError):
        make().services["x"] = service  # type: ignore[index]


def test_service_tenants_must_be_trusted_names():
    assert Service(target="127.0.0.1:80", permissions=("client",), tenants=("acme",)).tenants == (
        "acme",
    )
    for tenants in ((" acme",), ("",), (5,), ("x" * 257,)):
        with pytest.raises(NetworkConfigError):
            Service(target="127.0.0.1:80", permissions=("client",), tenants=tenants)


def test_labels_follow_the_label_pattern():
    assert make(labels=("linux", "gpu", "gpu")).labels == ("gpu", "linux")
    for bad in (
        ("Upper",),
        ("-lead",),
        ("",),
        ("a" * 64,),
        (3,),
        "gpu",
        tuple(f"l{i}" for i in range(33)),
    ):
        with pytest.raises(NetworkConfigError):
            make(labels=bad)


class _Admission:
    def admit(self, offer):
        return True

    def release(self, offer, outcome):
        return None


def test_admission_needs_admit_and_release():
    queued = {
        "queues": ("default",),
        "job_permissions": ("client",),
        "claim_permissions": ("runner",),
    }
    assert make(admission=_Admission(), **queued).admission is not None
    with pytest.raises(NetworkConfigError, match="admit"):
        make(admission=object(), **queued)
    with pytest.raises(NetworkConfigError, match="admit"):
        make(admission=type("Half", (), {"admit": lambda self, offer: True})(), **queued)


def test_admission_needs_queues():
    with pytest.raises(NetworkConfigError, match="network.admission requires network.queues"):
        make(admission=_Admission())


def test_expose_rejects_string_keys_with_a_hint():
    name = "Runner.status"
    with pytest.raises(NetworkConfigError, match="endpoint methods"):
        make(expose=(name,))
    with pytest.raises(NetworkConfigError, match="endpoint methods"):
        make(expose=(3,))


def test_expose_keeps_the_endpoints_as_a_tuple():
    assert make(expose=[_endpoint]).expose == (_endpoint,)


def test_scopes_keeps_a_model_class_key():
    assert make(scopes={Items: "owner"}).scopes[Items] == "owner"


def test_scopes_keeps_a_vector_model_with_the_multi_writer_scope():
    assert make(scopes={VectorItems: "multi_writer"}).scopes[VectorItems] == "multi_writer"


def test_scopes_keeps_a_model_whose_table_name_is_a_template():
    # Vector models and constellations name their table with a placeholder; scopes match a
    # model by its qualified name, so the table name needs no pattern here.
    class TemplatedChunks:
        __tablename__ = "{main}_chunks"

        @classmethod
        def get_vector_spec(cls):
            return {}

    assert make(scopes={TemplatedChunks: "multi_writer"}).scopes[TemplatedChunks] == "multi_writer"


def test_scopes_refuses_a_framework_table_or_a_class_without_a_table():
    class Framework:
        __tablename__ = "_stackemic_jobs"

    class NoTable:
        pass

    for key in (Framework, NoTable):
        with pytest.raises(NetworkConfigError, match="network.scopes keys"):
            make(scopes={key: "local"})


def test_scopes_keeps_a_callable_key_with_a_job_scope():
    network = make(scopes={_endpoint: "local"})
    assert network.scopes[_endpoint] == "local"
    assert make(scopes={_endpoint: "gpu"}).scopes[_endpoint] == "gpu"


def test_scope_defaults_to_local():
    assert make().scope == "local"
    assert make(scope="network").scope == "network"


def test_view_size_and_idle_session_defaults():
    network = make()
    assert network.view_size == 8
    assert network.idle_session_seconds == 60.0


@pytest.mark.parametrize("value", [1, 33, True, 8.0])
def test_view_size_must_be_an_integer_from_two_to_thirty_two(value):
    with pytest.raises(NetworkConfigError, match="network.view_size must be in 2..32"):
        make(view_size=value)


def test_light_stream_budget_defaults_to_64():
    assert make().light_stream_budget == 64


def test_light_stream_budget_accepts_the_transport_maximum():
    assert make(light_stream_budget=96).light_stream_budget == 96


def test_light_stream_budget_fits_the_bidirectional_streams_of_a_connection():
    from stackemic.mesh.transport import MAX_BI_STREAMS, MAX_LIGHT_STREAM_BUDGET
    from stackemic.runtime.network.rpc import MAX_CONCURRENT_STREAMS

    # A budget above this would make QUIC block the next stream open instead of a stream_limit refusal.
    assert MAX_CONCURRENT_STREAMS + MAX_LIGHT_STREAM_BUDGET <= MAX_BI_STREAMS


@pytest.mark.parametrize("value", [0, 97, 1024, True, 2.5])
def test_light_stream_budget_must_be_in_range(value):
    with pytest.raises(NetworkConfigError, match=r"network.light_stream_budget must be in 1\.\.96"):
        make(light_stream_budget=value)


def test_idle_session_seconds_must_exceed_the_rpc_timeout():
    with pytest.raises(NetworkConfigError, match="idle_session_seconds must exceed"):
        make(idle_session_seconds=30.0, rpc_timeout_seconds=30.0)


def test_lease_permissions_keeps_each_prefix_with_sorted_names_and_is_frozen():
    network = make(lease_permissions={"svc.": ("runner", "admin"), "network.probe": ["runner"]})
    assert dict(network.lease_permissions) == {
        "svc.": ("admin", "runner"),
        "network.probe": ("runner",),
    }
    assert make().lease_permissions == {}
    with pytest.raises(TypeError):
        network.lease_permissions["x"] = ("client",)  # type: ignore[index]


@pytest.mark.parametrize("prefix", ["", ".svc", "bad name", "x" * 129, 3, None])
def test_lease_permissions_refuses_a_key_that_is_not_a_lease_name_prefix(prefix):
    with pytest.raises(NetworkConfigError, match="lease name prefixes"):
        make(lease_permissions={prefix: ("runner",)})


@pytest.mark.parametrize(
    ("roles", "message"),
    [(("No Body",), "invalid name"), ((), "non-empty tuple"), ("runner", "non-empty tuple")],
)
def test_lease_permissions_refuses_names_outside_the_grammar(roles, message):
    with pytest.raises(NetworkConfigError, match=rf"lease_permissions\['svc.'\] .*{message}"):
        make(lease_permissions={"svc.": roles})


@pytest.mark.parametrize("value", [0, -1.0])
def test_lease_grace_seconds_must_be_positive(value):
    with pytest.raises(NetworkConfigError, match="lease_grace_seconds must be > 0"):
        make(lease_grace_seconds=value)
    assert make().lease_grace_seconds == 2.0


def test_live_entries_must_be_model_classes():
    for bad in ("items", Plain, Framework, VectorItems):
        with pytest.raises(
            NetworkConfigError, match="network.live entries must be model classes with a table"
        ):
            make(live=(bad,))
    assert make(live=[Items]).live == (Items,)


def _access() -> Access:
    return Access(permissions=("client", "runner"), roles={"worker": ("client", "runner")})


def test_validate_network_access_expands_network_roles():
    assert validate_network_access(make(roles=("worker", "admin")), _access()) == (
        "admin",
        "client",
        "runner",
    )


@pytest.mark.parametrize(
    ("options", "label"),
    [
        ({"roles": ("gone",)}, "network.roles"),
        ({"job_permissions": ("gone",)}, "network.job_permissions"),
        ({"data_permissions": ("gone",)}, "network.data_permissions"),
        ({"claim_permissions": ("gone",)}, "network.claim_permissions"),
        ({"lease_permissions": {"svc.": ("gone",)}}, "network.lease_permissions"),
        (
            {"services": {"web": Service(target="127.0.0.1:80", permissions=("gone",))}},
            "network.services",
        ),
        # A role name is a grant name, never a permission.
        ({"data_permissions": ("worker",)}, "network.data_permissions"),
    ],
)
def test_validate_network_access_refuses_an_undeclared_name(options, label):
    with pytest.raises(NetworkConfigError, match=label):
        validate_network_access(make(**options), _access())


def test_validate_network_access_needs_a_claim_permission_for_queues():
    network = make(
        roles=("client",),
        queues=("default",),
        job_permissions=("client",),
        claim_permissions=("runner",),
    )
    with pytest.raises(NetworkConfigError, match="claim_permissions"):
        validate_network_access(network, _access())


def test_the_advertised_functions_join_the_advertised_keys() -> None:
    network = Network(
        transport=FakeTransport(),
        roles=("client",),
        advertised_keys=("static", "both"),
        advertise={"both": lambda: 1, "models": lambda: []},
    )

    assert network.advertised_keys == ("static", "both", "models")


@pytest.mark.parametrize(
    "options,message",
    [
        ({"advertise": {"models": 3}}, "advertise"),
        ({"advertise": {"": lambda: 1}}, "advertised_keys"),
        ({"capacity": 3}, "capacity"),
    ],
)
def test_invalid_capacity_and_advertise_values_are_refused(options: dict, message: str) -> None:
    with pytest.raises(NetworkConfigError, match=message):
        Network(transport=FakeTransport(), roles=("client",), **options)
