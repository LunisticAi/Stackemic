"""The node network between separate processes on separate networks, through a real relay.

Every node is a ``uvicorn`` process in its own container with its own SQLite file and key
directory (``docker/compose.yml``). The tests run in file order on one topology and build on each
other. They assert only through each node's HTTP endpoints and the ``stackemic network`` CLI,
never by reading a database of another container.

The ``local`` run puts every node on an internal network: nodes on different networks reach each
other only through a self-hosted ``iroh-relay``, and ``direct_a`` and ``direct_b`` share one
network and also get a direct path. The ``internet`` run (``docker/internet.yml``) gives every
network internet access and uses the public https relay in ``STACKEMIC_E2E_INTERNET_RELAYS``; it
is skipped without that variable.
"""

from __future__ import annotations

import os
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Iterator

import pytest
from stackemic.mesh.blobs import piece_count
from stackemic.mesh.protocol import PEER_PROTOCOLS

from .harness import COMPOSE_FILE, INTERNET_COMPOSE_FILE, Topology, docker_available, eventually

pytestmark = [pytest.mark.e2e, pytest.mark.integration]

CORE = ("admin", "runner_1", "runner_2", "tenant")
RUNNERS = ("runner_1", "runner_2")
NODE_PERMISSIONS = {
    "admin": ["admin", "client"],
    "runner_1": ["client", "runner"],
    "runner_2": ["client", "runner"],
    "tenant": ["client"],
    "direct_a": ["client"],
    "direct_b": ["client"],
    "late": ["client"],
}
TICKET_ROLES = {"runner_1": "client,runner", "runner_2": "client,runner"}
TENANTS = {"tenant": "t1"}
INTERNET_RELAYS = os.environ.get("STACKEMIC_E2E_INTERNET_RELAYS", "")
IDS: dict[str, str] = {}
TICKETS: dict[str, str] = {}
STARTED: list[str] = []
INTERNET: list[bool] = [False]


@pytest.fixture(scope="module", params=["local", "internet"])
def topology(request: pytest.FixtureRequest) -> Iterator[Topology]:
    internet = request.param == "internet"
    if internet and not INTERNET_RELAYS:
        pytest.skip("the internet run needs STACKEMIC_E2E_INTERNET_RELAYS (a public https relay)")
    reason = docker_available()
    if reason is not None:
        pytest.skip(f"Docker is not available: {reason}")
    IDS.clear()
    TICKETS.clear()
    STARTED.clear()
    INTERNET[0] = internet
    files = (COMPOSE_FILE, INTERNET_COMPOSE_FILE) if internet else (COMPOSE_FILE,)
    value = Topology(compose_files=files)
    if internet:
        value.environment["STACKEMIC_E2E_INTERNET_RELAYS"] = INTERNET_RELAYS
    try:
        value.build()
        yield value
    finally:
        value.down()


@pytest.fixture(autouse=True)
def _logs_on_failure(request: pytest.FixtureRequest, topology: Topology) -> Iterator[None]:
    failed = request.session.testsfailed
    yield
    if request.session.testsfailed > failed:
        print(topology.logs())


def join(topology: Topology, service: str) -> None:
    ticket = topology.invite(TICKET_ROLES.get(service, "client"), TENANTS.get(service))
    TICKETS[service] = ticket
    topology.up(service, env={f"TICKET_{service.upper()}": ticket})
    IDS[service] = topology.node_id(service)
    STARTED.append(service)


def through_relay() -> str | None:
    """The path between nodes on different networks: ``relay`` in the local run.

    Over the internet, hole punching through the NAT of this machine may give a direct path.
    """

    return None if INTERNET[0] else "relay"


def connected(topology: Topology, service: str, others: tuple[str, ...], path: str | None = None):
    """Whether ``service`` sees every node of ``others`` as connected, or as alive when it keeps no
    session with it (a node holds a bounded view of the network). A ``path`` needs a session."""

    views = topology.views(service)
    states = ("connected",) if path is not None else ("connected", "alive")
    return all(
        views.get(IDS[other], {}).get("state") in states
        and (path is None or views[IDS[other]].get("path") == path)
        for other in others
        if other != service
    )


def summary(topology: Topology, service: str) -> dict[str, Any]:
    """``state`` and ``path`` of every other node as ``service`` sees it, by service name."""

    names = {node_id: name for name, node_id in IDS.items()}
    return {
        names.get(node_id, node_id[:8]): (view["state"], view["path"])
        for node_id, view in topology.views(service).items()
    }


def digests(topology: Topology, services: tuple[str, ...]) -> dict[str, Any]:
    return {service: topology.call(service, "digest") for service in services}


def same_state(topology: Topology, services: tuple[str, ...]) -> bool:
    found = digests(topology, services)
    notes = {service: topology.call(service, "notes") for service in services}
    first = services[0]
    return all(
        found[service] == found[first] and notes[service] == notes[first] for service in services
    )


def note_ids(topology: Topology, service: str) -> set[str]:
    return {note["id"] for note in topology.call(service, "notes")}


def shared() -> tuple[str, ...]:
    """The started nodes without a tenant certificate."""

    return tuple(service for service in STARTED if service != "tenant")


def test_join_through_the_relay(topology: Topology) -> None:
    topology.up("relay", "admin")
    IDS["admin"] = topology.node_id("admin")
    STARTED.append("admin")
    for service in ("runner_1", "runner_2", "tenant"):
        join(topology, service)
    for service in CORE:
        eventually(
            lambda: connected(topology, service, CORE, path=through_relay()),
            90,
            f"{service} connects to every core node through the relay",
            observe=lambda: summary(topology, service),
        )

    def members(service: str) -> dict[str, list[str]]:
        import json

        rows = json.loads(topology.cli(service, "members"))
        return {row["node_id"]: row["permissions"] for row in rows if not row["revoked"]}

    expected = {IDS[service]: NODE_PERMISSIONS[service] for service in CORE}
    for service in CORE:
        eventually(
            lambda: members(service) == expected,
            60,
            f"members on {service} lists the four nodes with their roles",
            observe=lambda: members(service),
        )


def test_two_nodes_on_one_network_take_the_direct_path(topology: Topology) -> None:
    join(topology, "direct_a")
    join(topology, "direct_b")
    # A node keeps a bounded view, so the two nodes may hold no session yet: a call opens one.
    for service, other in (("direct_a", "direct_b"), ("direct_b", "direct_a")):
        eventually(
            lambda: (
                topology.call(
                    service, "call", {"node": IDS[other], "operation": "Control.whoami"}
                ).get("data")
                is not None
            ),
            90,
            f"{service} calls {other}",
        )
    eventually(
        lambda: connected(topology, "direct_a", ("direct_b",), path="direct"),
        90,
        "direct_a reaches direct_b on the direct path",
        observe=lambda: summary(topology, "direct_a"),
    )
    eventually(
        lambda: connected(topology, "direct_b", ("direct_a",), path="direct"),
        90,
        "direct_b reaches direct_a on the direct path",
        observe=lambda: summary(topology, "direct_b"),
    )
    eventually(
        lambda: connected(topology, "direct_a", ("admin",), path=through_relay()),
        90,
        "direct_a reaches admin through the relay",
        observe=lambda: summary(topology, "direct_a"),
    )


def test_each_node_keeps_a_bounded_view(topology: Topology) -> None:
    def holds(service: str) -> bool:
        views = topology.views(service)
        chosen = [view for view in views.values() if view.get("view")]
        known = all(
            views.get(IDS[other], {}).get("state") in ("connected", "alive")
            for other in STARTED
            if other != service
        )
        return 0 < len(chosen) <= 3 and known

    for service in STARTED:
        eventually(
            lambda: holds(service),
            90,
            f"{service} keeps at most 3 view peers and sees every other node",
            observe=lambda: summary(topology, service),
        )


def test_a_vector_written_on_one_node_is_found_on_every_node(topology: Topology) -> None:
    topology.call("runner_1", "add_doc", {"key": "doc-1", "text": "a vector written on runner_1"})
    for service in ("admin", "direct_a", "direct_b", "runner_2"):
        eventually(
            lambda: (
                "doc-1"
                in topology.call(service, "search_docs", {"text": "a vector written on runner_1"})[
                    "keys"
                ]
            ),
            90,
            f"{service} finds the vector of runner_1",
        )


def certificate_expiry(topology: Topology, service: str) -> float:
    import json

    return float(json.loads(topology.cli(service, "status"))["certificate_expires_at"])


def test_certificates_renew_between_processes(topology: Topology) -> None:
    """Certificates last 300 s here and renew 240 s before expiry, through the admin session."""

    before = {service: certificate_expiry(topology, service) for service in ("admin", "runner_1")}
    for service, expiry in before.items():
        eventually(
            lambda: certificate_expiry(topology, service) > expiry,
            150,
            f"{service} renews its certificate",
        )
    eventually(
        lambda: connected(topology, "runner_1", CORE),
        90,
        "runner_1 stays connected with its renewed certificate",
        observe=lambda: summary(topology, "runner_1"),
    )


def test_peer_calls_follow_the_exposed_roles(topology: Topology) -> None:
    answer = topology.call(
        "runner_1", "call", {"node": IDS["admin"], "operation": "Control.whoami"}
    )
    assert answer == {
        "data": {
            "node_id": IDS["admin"],
            "caller": IDS["runner_1"],
            "granted": ["client", "runner"],
        }
    }
    refused = topology.call(
        "tenant", "call", {"node": IDS["admin"], "operation": "Control.admin_ping"}
    )
    assert refused == {"error": "permission_denied"}
    hidden = topology.call(
        "runner_1", "call", {"node": IDS["admin"], "operation": "Control.status"}
    )
    assert hidden == {"error": "peer_unauthorized"}


def job_state(topology: Topology, job_id: str) -> dict[str, Any]:
    return topology.call("admin", "job_status", {"job_id": job_id})


def runs(topology: Topology) -> list[dict[str, Any]]:
    return [run for service in RUNNERS for run in topology.call(service, "runs")]


def test_routed_jobs_run_once_on_a_runner(topology: Topology) -> None:
    tags = [f"job-{index}" for index in range(5)]
    jobs = {tag: topology.call("admin", "submit", {"tag": tag})["job_id"] for tag in tags}
    runner_ids = {IDS["runner_1"], IDS["runner_2"]}
    for tag, job_id in jobs.items():
        state = eventually(
            lambda: (found := job_state(topology, job_id))["state"] == "succeeded" and found,
            90,
            f"job {tag} succeeds",
            observe=lambda: job_state(topology, job_id),
        )
        assert state["node_id"] in runner_ids
    executed = [run["tag"] for run in runs(topology)]
    assert sorted(tag for tag in executed if tag in jobs) == sorted(tags)


def test_a_job_moves_to_the_other_runner_when_its_runner_dies(topology: Topology) -> None:
    job_id = topology.call("admin", "submit", {"tag": "long", "sleep": 20.0})["job_id"]
    victim = eventually(
        lambda: next(
            (
                service
                for service in RUNNERS
                if any(run["tag"] == "long" for run in topology.call(service, "runs"))
            ),
            None,
        ),
        60,
        "a runner starts the long job",
    )
    survivor = next(service for service in RUNNERS if service != victim)
    topology.kill(victim)
    state = eventually(
        lambda: (found := job_state(topology, job_id))["state"] == "succeeded" and found,
        120,
        "the long job succeeds after its runner died",
        observe=lambda: job_state(topology, job_id),
    )
    assert state["node_id"] == IDS[survivor]
    assert state["attempt"] >= 2
    topology.start(victim)
    assert topology.node_id(victim) == IDS[victim]
    eventually(
        lambda: connected(topology, victim, ("admin",)),
        90,
        f"{victim} reconnects to admin",
        observe=lambda: summary(topology, victim),
    )


def test_a_job_pinned_to_one_node_runs_on_that_node(topology: Topology) -> None:
    for service in RUNNERS:
        job_id = topology.call(
            "admin", "submit", {"tag": f"pinned-{service}", "node": IDS[service]}
        )["job_id"]
        state = eventually(
            lambda: (found := job_state(topology, job_id))["state"] == "succeeded" and found,
            90,
            f"the job pinned to {service} succeeds",
            observe=lambda: job_state(topology, job_id),
        )
        assert state["node_id"] == IDS[service]
        assert [run["tag"] for run in topology.call(service, "runs")].count(
            f"pinned-{service}"
        ) == 1


def test_a_cancelled_job_stops_on_its_runner(topology: Topology) -> None:
    job_id = topology.call("admin", "submit", {"tag": "cancel-me", "sleep": 120.0})["job_id"]
    eventually(
        lambda: any(run["tag"] == "cancel-me" for run in runs(topology)),
        60,
        "a runner starts the job to cancel",
    )
    topology.call("admin", "cancel_job", {"job_id": job_id})
    eventually(
        lambda: job_state(topology, job_id)["state"] == "cancelled",
        60,
        "the cancelled job ends as cancelled on the admin",
        observe=lambda: job_state(topology, job_id),
    )


def remote_status(topology: Topology, service: str, job_id: str) -> dict[str, Any]:
    return topology.call(service, "job_status_remote", {"job_id": job_id, "origin": IDS["admin"]})


def test_any_node_reads_a_routed_job_and_its_result_on_the_origin(topology: Topology) -> None:
    submitted = topology.call("admin", "submit", {"tag": "remote-status"})
    job_id = submitted["job_id"]
    assert submitted["origin_node"] == IDS["admin"]
    state = eventually(
        lambda: (
            (found := remote_status(topology, "direct_a", job_id))["state"] == "succeeded" and found
        ),
        90,
        "direct_a reads the routed job as succeeded on the admin",
        observe=lambda: remote_status(topology, "direct_a", job_id),
    )
    assert state["origin_node"] == IDS["admin"]
    assert state["node_id"] in {IDS["runner_1"], IDS["runner_2"]}
    assert state["result"] == {"tag": "remote-status"}
    # The runner reads it on the origin too, and a node bound to a tenant does not see a job
    # without that tenant.
    assert remote_status(topology, "runner_1", job_id)["result"] == {"tag": "remote-status"}
    assert remote_status(topology, "tenant", job_id) == {"state": None}
    assert remote_status(topology, "direct_a", "00000000-0000-0000-0000-000000000000") == {
        "state": None
    }


def test_any_node_cancels_a_routed_job_on_the_origin(topology: Topology) -> None:
    job_id = topology.call("admin", "submit", {"tag": "remote-cancel", "sleep": 120.0})["job_id"]
    eventually(
        lambda: any(run["tag"] == "remote-cancel" for run in runs(topology)),
        60,
        "a runner starts the job that direct_a cancels",
    )
    answer = topology.call(
        "direct_a", "cancel_job_remote", {"job_id": job_id, "origin": IDS["admin"]}
    )
    assert answer["state"] in {"pending", "running", "cancelled"}
    eventually(
        lambda: remote_status(topology, "direct_a", job_id)["state"] == "cancelled",
        60,
        "the job that direct_a cancelled ends as cancelled on the admin",
        observe=lambda: remote_status(topology, "direct_a", job_id),
    )
    assert job_state(topology, job_id)["state"] == "cancelled"


def test_replication_of_both_policies_converges(topology: Topology) -> None:
    writers = shared() + ("tenant",)
    for service in writers:
        # A node bound to a tenant writes only rows of its tenant: the others refuse the rest.
        tenant = {"tenant": TENANTS[service]} if service in TENANTS else {}
        topology.call(service, "write_notes", {"prefix": f"n-{service}", "count": 50, **tenant})
    edited = [f"n-admin-{index:04d}" for index in range(20)]
    eventually(
        lambda: all(
            set(edited) <= note_ids(topology, service) for service in ("runner_1", "runner_2")
        ),
        90,
        "the admin notes reach the runners",
    )
    with ThreadPoolExecutor(max_workers=2) as pool:
        titles = pool.submit(
            topology.call, "admin", "edit_notes", {"notes": edited, "title": "from-admin"}
        )
        bodies = pool.submit(
            topology.call, "runner_1", "edit_notes", {"notes": edited, "body": "from-runner_1"}
        )
        assert titles.result() == {"edited": 20}
        assert bodies.result() == {"edited": 20}
    deleted = edited[:5]
    for note in deleted:
        assert topology.call("runner_2", "delete_note", {"note": note}) == {"ok": True}
    for service in writers:
        topology.call(service, "write_profile", {"name": service})
    eventually(
        lambda: (
            same_state(topology, shared())
            and len(note_ids(topology, "admin")) == 50 * len(writers) - len(deleted)
        ),
        120,
        "every node without a tenant holds the same rows",
        observe=lambda: digests(topology, shared()),
    )
    notes = {note["id"]: note for note in topology.call("admin", "notes")}
    assert not set(deleted) & set(notes)
    assert len(notes) == 50 * len(writers) - len(deleted)
    for note in edited[5:]:
        assert (notes[note]["title"], notes[note]["body"]) == ("from-admin", "from-runner_1")
    profiles = {row["name"]: row for row in topology.call("admin", "profiles")}
    # The profiles table has no tenant column, so the profile of the tenant node stays local.
    assert set(profiles) == set(shared())
    assert "tenant" in {row["name"] for row in topology.call("tenant", "profiles")}
    foreign = profiles["runner_1"]["id"]
    assert topology.call("admin", "edit_profile", {"profile": foreign, "bio": "hijack"}) == {
        "error": "replica_not_owner"
    }
    for service in shared():
        bios = {row["name"]: row["bio"] for row in topology.call(service, "profiles")}
        assert bios["runner_1"] == ""


def test_tenant_rules_hold_between_processes(topology: Topology) -> None:
    t1 = topology.call("admin", "write_notes", {"prefix": "t1", "count": 5, "tenant": "t1"})["ids"]
    t2 = topology.call("admin", "write_notes", {"prefix": "t2", "count": 5, "tenant": "t2"})["ids"]
    public = topology.call("admin", "write_notes", {"prefix": "pub", "count": 5})["ids"]
    eventually(
        lambda: set(t1 + public) <= note_ids(topology, "tenant"),
        90,
        "notes of t1 and of no tenant reach the tenant node",
    )
    assert not set(t2) & note_ids(topology, "tenant")
    eventually(
        lambda: set(t2) <= note_ids(topology, "runner_1"),
        90,
        "notes of t2 reach a node without a tenant",
    )
    local = topology.call(
        "tenant", "write_note", {"title": "local", "tenant": "t2", "note": "local-t2"}
    )
    assert local == {"id": "local-t2"}
    untenanted = topology.call("tenant", "write_note", {"title": "local", "note": "local-none"})
    assert untenanted == {"id": "local-none"}
    marker = topology.call(
        "tenant", "write_note", {"title": "marker", "tenant": "t1", "note": "tenant-marker"}
    )
    assert marker == {"id": "tenant-marker"}
    for service in shared():
        eventually(
            lambda: "tenant-marker" in note_ids(topology, service),
            90,
            f"the marker of the tenant node reaches {service}",
        )
        # The tenant node wrote these before the marker; the other nodes refused them.
        assert not {"local-t2", "local-none"} & note_ids(topology, service)
    assert {"local-t2", "local-none"} <= note_ids(topology, "tenant")


def test_blobs_cross_between_processes_and_keep_their_tenant(topology: Topology) -> None:
    IDS.setdefault("runner_1", topology.node_id("runner_1"))
    shared_blob = topology.call("admin", "put_blob", {"seed": "shared", "size": 8 * 1024 * 1024})
    eventually(
        lambda: (
            topology.call("runner_1", "fetch_blob", {**shared_blob, "nodes": [IDS["admin"]]})
            == shared_blob
        ),
        180,
        "runner_1 fetches the shared blob from the admin through the relay",
    )
    eventually(
        lambda: (
            topology.call("runner_2", "fetch_blob", {**shared_blob, "nodes": [IDS["runner_1"]]})
            == shared_blob
        ),
        180,
        "runner_2 fetches the shared blob from runner_1",
    )
    t1 = topology.call("admin", "put_blob", {"seed": "t1", "size": 65536, "tenant": "t1"})
    t2 = topology.call("admin", "put_blob", {"seed": "t2", "size": 65536, "tenant": "t2"})
    eventually(
        lambda: topology.call("tenant", "fetch_blob", {**t1, "nodes": [IDS["admin"]]}) == t1,
        90,
        "the tenant node fetches a blob of its tenant",
    )
    refused = {"error": "blob_not_found"}
    assert topology.call("tenant", "fetch_blob", {**t2, "nodes": [IDS["admin"]]}) == refused
    assert topology.call("runner_1", "fetch_blob", {**t2, "nodes": [IDS["admin"]]}) == refused
    assert (
        topology.call("runner_1", "fetch_blob", {**t2, "tenant": "t2", "nodes": [IDS["admin"]]})
        == t2
    )
    assert topology.call("tenant", "fetch_blob", {**t2, "nodes": [IDS["runner_1"]]}) == refused


def test_streams_forwards_and_trees_cross_between_processes(topology: Topology) -> None:
    IDS.setdefault("runner_1", topology.node_id("runner_1"))
    IDS.setdefault("runner_2", topology.node_id("runner_2"))
    ticks = {"events": [{"n": 0}, {"n": 1}, {"n": 2}], "close_code": 1000}
    eventually(
        lambda: topology.call("runner_1", "stream_ticks", {"node_id": IDS["admin"]}) == ticks,
        90,
        "runner_1 reads the streaming route of the admin through the relay",
    )
    assert topology.call("runner_2", "stream_ticks", {"node_id": IDS["runner_1"]}) == ticks
    echoed = {"text": "hello over a websocket"}
    eventually(
        lambda: (
            topology.call(
                "runner_1", "echo_over_websocket", {"node_id": IDS["admin"], "text": echoed["text"]}
            )
            == echoed
        ),
        90,
        "runner_1 talks to the WebSocket route of the admin",
    )
    assert topology.call("admin", "start_echo") == {"port": 7071}
    forwarded = {"text": "bytes through a service forward"}
    eventually(
        lambda: (
            topology.call(
                "runner_1",
                "echo_over_forward",
                {"node_id": IDS["admin"], "text": forwarded["text"]},
            )
            == forwarded
        ),
        90,
        "runner_1 reaches the echo service of the admin through a forward",
    )
    tree = [
        {"path": "a.txt", "hex": b"alpha".hex(), "mode": "0644"},
        {"path": "bin/run.sh", "hex": b"#!/bin/sh\n".hex(), "mode": "0755"},
        {"path": "empty", "directory": True},
        {"path": "sub/b.txt", "hex": b"beta".hex(), "mode": "0644"},
    ]
    ref = topology.call("admin", "put_tree_probe")
    eventually(
        lambda: (
            topology.call("runner_1", "fetch_tree_probe", {**ref, "nodes": [IDS["admin"]]})
            == {"entries": tree}
        ),
        180,
        "runner_1 fetches the tree from the admin through the relay",
    )
    eventually(
        lambda: (
            topology.call("runner_2", "fetch_tree_probe", {**ref, "nodes": [IDS["runner_1"]]})
            == {"entries": tree}
        ),
        180,
        "runner_2 fetches the tree from runner_1",
    )


def blob_probe(topology: Topology, service: str, blob: dict[str, Any], **change: Any) -> dict:
    return topology.call(service, "blob_probe", {"sha256": blob["sha256"], **change})


def test_a_blob_comes_in_verified_pieces_from_many_peers(topology: Topology) -> None:
    """A 24 MiB blob has 24 pieces of 1 MiB; one piece is one ``blob.read`` here.

    ``admin``, ``runner_1``, and ``direct_a`` hold it. ``direct_b`` fetches it from every peer
    at once, then again while ``runner_1`` flips one byte of every answer.
    """

    mib = 1024 * 1024
    blob = topology.call("admin", "put_blob", {"seed": "pieces", "size": 24 * mib})
    assert piece_count(blob["size"]) == 24
    holders = ("admin", "runner_1", "direct_a")
    for service, source in (("runner_1", "admin"), ("direct_a", "runner_1")):
        eventually(
            lambda: topology.call(service, "fetch_blob", {**blob, "nodes": [IDS[source]]}) == blob,
            180,
            f"{service} fetches the blob from {source}",
        )
    expected = sorted(IDS[service] for service in holders)
    eventually(
        lambda: blob_holders(topology, "direct_b", blob) == expected,
        90,
        "direct_b lists the three holders of the blob",
        observe=lambda: blob_holders(topology, "direct_b", blob),
    )

    for service in holders:
        blob_probe(topology, service, blob, reset=True)
    assert topology.call("direct_b", "fetch_blob", blob) == blob
    served = {service: blob_probe(topology, service, blob) for service in holders}
    assert all(found["reads"] >= 1 for found in served.values()), served
    assert sum(found["reads"] for found in served.values()) >= 24, served
    assert sum(found["pieces"] for found in served.values()) >= 1, served

    assert topology.call("direct_b", "delete_blob", {"sha256": blob["sha256"]}) == {"deleted": True}
    assert not blob_held(topology, "direct_b", blob)
    for service in holders:
        blob_probe(topology, service, blob, reset=True)
    blob_probe(topology, "runner_1", blob, corrupt=True)
    try:
        assert topology.call("direct_b", "fetch_blob", blob) == blob
    finally:
        corrupt = blob_probe(topology, "runner_1", blob, corrupt=False)
    # The bad peer sent one wrong piece and was not asked again in that fetch.
    assert corrupt["reads"] == 1, corrupt
    honest = sum(blob_probe(topology, service, blob)["reads"] for service in ("admin", "direct_a"))
    assert honest >= 24


def blob_held(topology: Topology, service: str, blob: dict[str, Any]) -> bool:
    return topology.call(service, "has_blob", {"sha256": blob["sha256"]})["has"]


def blob_holders(topology: Topology, service: str, blob: dict[str, Any]) -> list[str]:
    return topology.call(service, "blob_holders", {"sha256": blob["sha256"]})["holders"]


def test_pins_and_garbage_collection_keep_a_readable_copy(topology: Topology) -> None:
    """``runner_2`` keeps at most 10 MiB and checks every second; the test blobs are 6 MiB.

    The blobs are pinned in the call that fetches them, so garbage collection cannot take one
    before the test looks at it. The scenario unpins instead of pinning after the fetch.
    """

    mib = 1024 * 1024
    for service in ("runner_1", "runner_2"):
        IDS.setdefault(service, topology.node_id(service))
    admin, runner_1, runner_2 = IDS["admin"], IDS["runner_1"], IDS["runner_2"]
    shared_blob = topology.call("admin", "put_blob", {"seed": "shared", "size": 8 * mib})
    blob_a = topology.call("admin", "put_blob", {"seed": "gc-a", "size": 6 * mib})
    blob_b = topology.call("admin", "put_blob", {"seed": "gc-b", "size": 6 * mib})
    for blob in (blob_a, blob_b):
        eventually(
            lambda: (
                topology.call("runner_2", "fetch_blob", {**blob, "nodes": [admin], "pin": True})
                == blob
                and blob_held(topology, "runner_2", blob)
            ),
            180,
            "runner_2 fetches and pins a blob from the admin through the relay",
        )
    # The 8 MiB blob of the earlier scenario, if runner_2 still holds it, is the oldest unpinned
    # blob; it goes first, as soon as the pinned blobs take the store over the limit.
    eventually(
        lambda: not blob_held(topology, "runner_2", shared_blob),
        60,
        "runner_2 collects the older blob that other nodes hold",
    )
    for blob in (blob_a, blob_b):
        eventually(
            lambda: blob_holders(topology, "runner_1", blob) == sorted([admin, runner_2]),
            60,
            "the holder rows of the admin and runner_2 reach runner_1",
            observe=lambda: blob_holders(topology, "runner_1", blob),
        )
    # Both blobs are pinned, so the 12 MiB stay although the limit is 10 MiB.
    time.sleep(3)
    assert blob_held(topology, "runner_2", blob_a)
    assert blob_held(topology, "runner_2", blob_b)
    topology.call("runner_2", "unpin_blob", {"sha256": blob_b["sha256"]})
    eventually(
        lambda: not blob_held(topology, "runner_2", blob_b),
        60,
        "runner_2 collects the unpinned blob, which the admin also holds",
    )
    assert blob_held(topology, "runner_2", blob_a)
    eventually(
        lambda: blob_holders(topology, "runner_1", blob_b) == [admin],
        60,
        "the holder rows of runner_2 for the collected blob leave runner_1",
        observe=lambda: blob_holders(topology, "runner_1", blob_b),
    )
    assert blob_holders(topology, "runner_1", blob_a) == sorted([admin, runner_2])
    only_here = topology.call("runner_2", "put_blob", {"seed": "gc-c", "size": 5 * mib})
    time.sleep(4)
    assert blob_held(topology, "runner_2", only_here), "a blob that no other node holds stays"
    assert blob_held(topology, "runner_2", blob_a)
    topology.call("runner_2", "unpin_blob", {"sha256": blob_a["sha256"]})
    eventually(
        lambda: not blob_held(topology, "runner_2", blob_a),
        60,
        "runner_2 collects the blob that it unpinned",
    )
    assert blob_held(topology, "runner_2", only_here)
    assert runner_1 != runner_2
    eventually(
        lambda: topology.call("runner_1", "fetch_blob", {**blob_a, "nodes": [admin]}) == blob_a,
        120,
        "runner_1 still fetches the collected blob from the admin",
    )


def test_admission_decides_where_a_routed_job_runs(topology: Topology) -> None:
    """``runner_1`` refuses the offers that carry ``{"admission": "decide"}``; ``runner_2`` admits.

    Only those offers depend on the refusal, so the job scenarios before this test still run
    on both runners. ``runner_2`` has the label ``e2e-admit``.
    """

    for service in RUNNERS:
        IDS.setdefault(service, topology.node_id(service))
    decide = {"admission": "decide"}
    # Two long jobs fill the two slots of runner_2, so the next job stays queued long enough
    # for runner_1 to be offered it, and to refuse it.
    for index in range(2):
        topology.call(
            "admin",
            "submit",
            {"tag": f"admission-fill-{index}", "sleep": 8.0, "requirements": decide},
        )
    eventually(
        lambda: (
            {"admission-fill-0", "admission-fill-1"}
            <= {run["tag"] for run in topology.call("runner_2", "runs")}
        ),
        60,
        "runner_2 starts both jobs that fill its slots",
    )
    submitted = topology.call(
        "admin", "submit", {"tag": "admission-decide", "requirements": decide}
    )["job_id"]
    eventually(
        lambda: any(
            row["dispatch_id"] == submitted and row["answer"] == "refuse"
            for row in topology.call("runner_1", "admissions")
        ),
        30,
        "runner_1 records that it refused the offer",
        observe=lambda: topology.call("runner_1", "admissions"),
    )
    assert not any(
        row["dispatch_id"] == submitted and row["outcome"] is not None
        for row in topology.call("runner_1", "admissions")
    )
    state = eventually(
        lambda: (found := job_state(topology, submitted))["state"] == "succeeded" and found,
        90,
        "the job that runner_1 refuses succeeds",
        observe=lambda: job_state(topology, submitted),
    )
    assert state["node_id"] == IDS["runner_2"]
    eventually(
        lambda: (
            [
                row["outcome"]
                for row in topology.call("runner_2", "admissions")
                if row["dispatch_id"] == submitted and row["outcome"] is not None
            ]
            == ["succeeded"]
        ),
        30,
        "runner_2 releases the admitted offer once, with the outcome succeeded",
    )
    time.sleep(2)
    mine = [
        row for row in topology.call("runner_2", "admissions") if row["dispatch_id"] == submitted
    ]
    assert [row["answer"] for row in mine if row["answer"] is not None] == ["admit"], mine
    assert [row["outcome"] for row in mine if row["outcome"] is not None] == ["succeeded"], mine
    assert not any(run["tag"] == "admission-decide" for run in topology.call("runner_1", "runs"))

    labelled = topology.call(
        "admin",
        "submit",
        {"tag": "admission-label", "requirements": {"labels": ["e2e-admit"]}},
    )["job_id"]
    state = eventually(
        lambda: (found := job_state(topology, labelled))["state"] == "succeeded" and found,
        90,
        "the job that needs the label e2e-admit succeeds",
        observe=lambda: job_state(topology, labelled),
    )
    assert state["node_id"] == IDS["runner_2"]
    assert not any(run["tag"] == "admission-label" for run in topology.call("runner_1", "runs"))

    missing = topology.call(
        "admin",
        "submit",
        {
            "tag": "admission-missing",
            "requirements": {"labels": ["e2e-missing"]},
            "placement_timeout_seconds": 3,
        },
    )["job_id"]
    failed = eventually(
        lambda: (found := job_state(topology, missing))["state"] == "failed" and found,
        60,
        "the job that no runner can take fails as unplaceable",
        observe=lambda: job_state(topology, missing),
    )
    assert failed["error"] == "Unplaceable"
    assert not any(run["tag"] == "admission-missing" for run in runs(topology))


def test_owner_routing_and_unix_forwards_cross_between_processes(topology: Topology) -> None:
    for service in RUNNERS:
        IDS.setdefault(service, topology.node_id(service))
    profile = topology.call("runner_1", "write_profile", {"name": "owned-by-runner_1"})["id"]
    eventually(
        lambda: (
            topology.call("admin", "owner_of", {"profile": profile}) == {"owner": IDS["runner_1"]}
        ),
        60,
        "the admin learns that runner_1 owns the profile",
    )
    assert topology.call("admin", "edit_profile", {"profile": profile, "bio": "hijack"}) == {
        "error": "replica_not_owner"
    }
    # On the owner, call_owner runs the endpoint in place and answers like the routed call.
    local = topology.call("runner_1", "edit_profile_at_owner", {"profile": profile, "bio": "here"})
    assert local == {"answer": {"ok": True}}
    edited = topology.call("admin", "edit_profile_at_owner", {"profile": profile, "bio": "routed"})
    assert edited == {"answer": {"ok": True}}
    for service in ("admin", "runner_2"):
        eventually(
            lambda: (
                {row["id"]: row["bio"] for row in topology.call(service, "profiles")}.get(profile)
                == "routed"
            ),
            60,
            f"the bio written by the owner reaches {service}",
        )
    unknown = topology.call("admin", "owner_of", {"profile": "no-such-profile"})
    assert unknown == {"error": "replica_owner_unknown"}
    assert topology.call("admin", "start_echo") == {"port": 7071}
    text = "bytes through a unix socket forward"
    eventually(
        lambda: (
            topology.call(
                "runner_1", "echo_over_unix_forward", {"node_id": IDS["admin"], "text": text}
            )
            == {"mode": "0o600", "text": text}
        ),
        90,
        "runner_1 reaches the echo service of the admin through a private Unix socket",
    )


def test_large_rows_cross_in_several_answers_and_a_row_too_large_is_refused(
    topology: Topology,
) -> None:
    """40 rows of 120 kB exceed one 4 MiB pull answer; a 4.2 MB row fits no answer at all."""

    big = topology.call(
        "admin", "write_notes", {"prefix": "big", "count": 40, "body_size": 120_000}
    )["ids"]
    eventually(
        lambda: same_state(topology, shared()),
        180,
        "the large rows reach every node",
        observe=lambda: digests(topology, shared()),
    )
    assert set(big) <= note_ids(topology, "runner_2")
    refused = topology.try_call(
        "admin", "write_notes", {"prefix": "huge", "count": 1, "body_size": 4_200_000}
    )
    assert refused is None
    assert "huge-0000" not in note_ids(topology, "admin")


def test_concurrent_edits_from_every_node_converge(topology: Topology) -> None:
    targets = [f"n-admin-{index:04d}" for index in range(5, 20)]
    writers = shared()
    written: set[str] = set()

    def edit_rounds(service: str) -> None:
        for round_ in range(5):
            title = f"{service}-{round_}"
            written.add(title)
            topology.call(
                service, "edit_notes", {"notes": targets, "title": title, "counter": round_}
            )

    with ThreadPoolExecutor(max_workers=len(writers)) as pool:
        for future in [pool.submit(edit_rounds, service) for service in writers]:
            future.result()
    eventually(
        lambda: same_state(topology, shared()),
        180,
        "concurrent edits from every node converge",
        observe=lambda: digests(topology, shared()),
    )
    notes = {note["id"]: note for note in topology.call("runner_2", "notes")}
    assert {notes[note]["title"] for note in targets} <= written


def test_a_partitioned_node_converges_after_the_heal(topology: Topology) -> None:
    topology.disconnect("runner_2", "lan_runner_2")
    eventually(
        lambda: topology.views("admin")[IDS["runner_2"]]["state"] == "dead",
        60,
        "admin sees runner_2 dead",
        observe=lambda: summary(topology, "admin"),
    )
    conflicted = [f"n-runner_1-{index:04d}" for index in range(10)]
    topology.call("admin", "edit_notes", {"notes": conflicted, "title": "admin-side"})
    topology.call("admin", "write_notes", {"prefix": "during-admin", "count": 5})
    time.sleep(1.5)
    topology.call("runner_2", "edit_notes", {"notes": conflicted, "title": "runner_2-side"})
    topology.call("runner_2", "write_notes", {"prefix": "during-runner_2", "count": 5})
    topology.connect("runner_2", "lan_runner_2")
    eventually(
        lambda: connected(topology, "admin", ("runner_2",)),
        90,
        "admin reconnects to runner_2",
        observe=lambda: summary(topology, "admin"),
    )
    eventually(
        lambda: same_state(topology, shared()),
        120,
        "both sides converge",
        observe=lambda: digests(topology, shared()),
    )
    notes = {note["id"]: note for note in topology.call("runner_1", "notes")}
    # The edit of runner_2 has the newer clock, so it wins on every node.
    assert {notes[note]["title"] for note in conflicted} == {"runner_2-side"}


def test_members_keep_working_while_the_admin_is_down(topology: Topology) -> None:
    topology.stop("admin")
    written = topology.call("runner_1", "write_notes", {"prefix": "no-admin", "count": 10})["ids"]
    others = tuple(service for service in shared() if service not in ("admin", "runner_1"))
    for service in others:
        eventually(
            lambda: set(written) <= note_ids(topology, service),
            90,
            f"{service} reads runner_1 without the admin",
        )
    answer = topology.call(
        "runner_2", "call", {"node": IDS["runner_1"], "operation": "Control.whoami"}
    )
    assert answer["data"]["node_id"] == IDS["runner_1"]
    topology.start("admin")
    eventually(
        lambda: same_state(topology, shared()),
        120,
        "the admin catches up after its restart",
        observe=lambda: digests(topology, shared()),
    )


def test_a_restarted_node_keeps_its_identity_and_catches_up(topology: Topology) -> None:
    import json

    before = json.loads(topology.cli("runner_1", "status"))
    topology.stop("runner_1")
    written = topology.call("admin", "write_notes", {"prefix": "restart", "count": 100})["ids"]
    topology.start("runner_1")
    after = json.loads(topology.cli("runner_1", "status"))
    # Certificates renew during the run, so only the identity and a valid certificate must hold.
    assert after["node"] == before["node"]
    assert after["certificate_expires_at"] > time.time()
    eventually(
        lambda: set(written) <= note_ids(topology, "runner_1"),
        120,
        "the restarted node reads the notes written while it was down",
    )
    eventually(
        lambda: same_state(topology, shared()),
        120,
        "the restarted node converges",
        observe=lambda: digests(topology, shared()),
    )


def test_a_late_node_converges_after_compaction(topology: Topology) -> None:
    churn = topology.call("admin", "write_notes", {"prefix": "churn", "count": 200})["ids"]
    eventually(
        lambda: same_state(topology, shared()),
        180,
        "every node holds the new notes",
        observe=lambda: digests(topology, shared()),
    )
    base = {service: topology.call(service, "log")["changes"] for service in shared()}
    for round_ in range(10):
        topology.call("admin", "edit_notes", {"notes": churn, "title": f"round-{round_}"})
    eventually(
        lambda: same_state(topology, shared()),
        180,
        "every node holds the churned notes",
        observe=lambda: digests(topology, shared()),
    )
    # Compaction runs every heartbeat * 30 = 15 s on changes older than the 2 s retention. Of
    # the ten title updates of each note only the newest stays, so each log grows by one change
    # per note at most.
    eventually(
        lambda: all(
            topology.call(service, "log")["changes"] <= base[service] + len(churn) + 50
            for service in shared()
        ),
        120,
        "every node compacts its change log",
        observe=lambda: {service: topology.call(service, "log") for service in shared()},
    )
    join(topology, "late")
    eventually(
        lambda: same_state(topology, shared()),
        180,
        "the late node converges from compacted logs",
        observe=lambda: digests(topology, shared()),
    )
    titles = {note["title"] for note in topology.call("late", "notes") if note["id"] in churn}
    assert titles == {"round-9"}


def test_relay_loss_keeps_the_direct_path_and_heals(topology: Topology) -> None:
    if INTERNET[0]:
        pytest.skip("the public relay of the internet run cannot be stopped")
    topology.stop("relay")
    try:
        eventually(
            lambda: all(
                topology.views("admin")[IDS[service]]["state"] == "dead"
                for service in ("runner_1", "runner_2", "tenant", "late")
            ),
            60,
            "nodes on other networks become dead without the relay",
            observe=lambda: summary(topology, "admin"),
        )
        # A node keeps a bounded view: direct_a may have known direct_b without a session. It then
        # chooses direct_b when the nodes behind the relay are dead, and dials its direct address.
        eventually(
            lambda: connected(topology, "direct_a", ("direct_b",), path="direct"),
            120,
            "direct_a keeps or opens the direct path without the relay",
            observe=lambda: summary(topology, "direct_a"),
        )
        topology.call("admin", "write_notes", {"prefix": "outage-admin", "count": 3})
        topology.call("direct_a", "write_notes", {"prefix": "outage-direct_a", "count": 3})
        eventually(
            lambda: {"outage-direct_a-0000"} <= note_ids(topology, "direct_b"),
            60,
            "direct_b reads direct_a without the relay",
        )
    finally:
        topology.start("relay")
    for service in shared():
        eventually(
            lambda: connected(topology, service, shared()),
            120,
            f"{service} reconnects to every node",
            observe=lambda: summary(topology, service),
        )
    eventually(
        lambda: same_state(topology, shared()),
        120,
        "writes made during the outage converge",
        observe=lambda: digests(topology, shared()),
    )


def test_a_node_of_another_version_is_visible_and_an_incompatible_one_is_isolated(
    topology: Topology,
) -> None:
    def runner_2() -> dict[str, Any]:
        return topology.views("admin").get(IDS["runner_2"], {})

    topology.up("runner_2", env={"APP_VERSION_RUNNER_2": "9.9.9"})
    eventually(
        lambda: (
            runner_2().get("application_version") == "9.9.9"
            and runner_2().get("state") in ("connected", "alive")
        ),
        90,
        "the admin shows runner_2 connected with application version 9.9.9",
        observe=runner_2,
    )

    topology.up("runner_2", env={"PROTOCOLS_RUNNER_2": "99"})
    eventually(
        lambda: runner_2().get("state") == "incompatible" and runner_2().get("protocols") == [99],
        90,
        "the admin shows runner_2 incompatible with protocols [99]",
        observe=runner_2,
    )

    topology.up("runner_2", env={"APP_VERSION_RUNNER_2": "", "PROTOCOLS_RUNNER_2": ""})
    eventually(
        lambda: (
            runner_2().get("state") in ("connected", "alive")
            and runner_2().get("protocol") == max(PEER_PROTOCOLS)
        ),
        90,
        f"the admin shows runner_2 connected with protocol {max(PEER_PROTOCOLS)} again",
        observe=runner_2,
    )


def test_expired_and_garbled_tickets_are_refused(topology: Topology) -> None:
    expired = (
        topology.cli("admin", "invite", "--roles", "client", "--ttl", "1").strip().splitlines()[-1]
    )
    time.sleep(3)
    for ticket in (expired, "stackemic-invite:garbled"):
        refused = topology.compose(
            "exec",
            "-T",
            "direct_a",
            "env",
            f"STACKEMIC_E2E_DATA=/tmp/refused-{len(ticket)}",
            "stackemic",
            "network",
            "join",
            "--app",
            "node_app:api",
            ticket,
            check=False,
        )
        assert refused.returncode != 0, refused.stdout
        assert "error" in refused.stderr


def test_revocation_closes_every_session_of_the_node(topology: Topology) -> None:
    import json

    receipt = json.loads(topology.cli("admin", "revoke", IDS["tenant"], "--reason", "end of test"))
    assert receipt["node_id"] == IDS["tenant"]
    for service in shared():
        eventually(
            lambda: topology.views(service).get(IDS["tenant"], {}).get("state") != "connected",
            30,
            f"{service} closes its session with the revoked node",
            observe=lambda: summary(topology, service),
        )
    answer = topology.call("tenant", "call", {"node": IDS["admin"], "operation": "Control.whoami"})
    assert "error" in answer
    # A ticket works once: a second join with the ticket of the tenant node is refused, also
    # with a new node key.
    second = topology.compose(
        "exec",
        "-T",
        "tenant",
        "env",
        "STACKEMIC_E2E_DATA=/tmp/again",
        "stackemic",
        "network",
        "join",
        "--app",
        "node_app:api",
        TICKETS["tenant"],
        check=False,
    )
    assert second.returncode != 0
    assert "error" in second.stderr


def test_the_admin_takes_new_roles_that_members_honor(topology: Topology) -> None:
    """The admin gets the runner role with ``stackemic network roles`` while it is stopped, and
    after its restart a member accepts it on routes that only the runner role may use."""

    import json

    def run_cli(*argv: str) -> dict[str, Any]:
        result = topology.compose(
            "run",
            "--rm",
            "--no-deps",
            "--entrypoint",
            "stackemic",
            "admin",
            "network",
            *argv,
            "--app",
            "node_app:api",
        )
        return json.loads(result.stdout)

    def ping() -> Any:
        return topology.call(
            "admin", "call", {"node": IDS["runner_1"], "operation": "Control.runner_ping"}
        )

    def ticks() -> Any:
        return topology.call(
            "admin", "stream_ticks", {"node_id": IDS["runner_1"], "route": "runner_ticks"}
        )

    # Do not depend on earlier tests: both nodes run, and the admin reaches runner_1.
    topology.start("admin", "runner_1")
    eventually(
        lambda: topology.views("admin").get(IDS["runner_1"], {}).get("state") == "connected",
        90,
        "the admin connects to runner_1",
        observe=lambda: topology.views("admin").get(IDS["runner_1"]),
    )
    assert ping() == {"error": "permission_denied"}
    assert ticks() == {"error": "permission_denied"}

    topology.stop("admin")
    topology.environment["STACKEMIC_E2E_ADMIN_ROLES"] = "admin,client,runner"
    before = run_cli("status")
    assert before["permissions"] == ["admin", "client"]
    assert before["configured_permissions"] == ["admin", "client", "runner"]
    receipt = run_cli("roles")
    assert receipt["changed"] is True and receipt["node"] == IDS["admin"]
    assert receipt["permissions"] == ["admin", "client", "runner"]
    assert run_cli("roles")["changed"] is False

    # The new environment recreates the container; the admin keeps its volume and identity.
    topology.up("admin")
    assert topology.node_id("admin") == IDS["admin"]
    eventually(
        lambda: "runner" in topology.views("runner_1").get(IDS["admin"], {}).get("permissions", []),
        90,
        "runner_1 lists the admin with the runner role",
        observe=lambda: topology.views("runner_1").get(IDS["admin"]),
    )
    eventually(
        lambda: ping() == {"data": {"pong": IDS["runner_1"]}},
        90,
        "runner_1 accepts the admin on a route for the runner role",
        observe=ping,
    )
    assert ticks() == {"events": [{"n": 0}], "close_code": 1000}
    after = json.loads(topology.cli("admin", "status"))
    assert after["permissions"] == ["admin", "client", "runner"]
    assert "configured_permissions" not in after


def test_the_admin_changes_the_roles_of_a_member_through_the_relay(topology: Topology) -> None:
    """``stackemic network grant`` takes the runner permission from a member and gives it back,
    while both nodes keep running."""

    def ping() -> Any:
        return topology.call(
            "runner_1", "call", {"node": IDS["runner_2"], "operation": "Control.runner_ping"}
        )

    topology.start("admin", "runner_1", "runner_2")
    pong = {"data": {"pong": IDS["runner_2"]}}
    eventually(
        lambda: ping() == pong,
        90,
        "runner_2 accepts runner_1 on a route for the runner permission",
        observe=ping,
    )

    topology.cli("admin", "grant", IDS["runner_1"], "--roles", "client")
    eventually(
        lambda: ping() != pong,
        90,
        "runner_2 refuses runner_1 after it lost the runner permission",
        observe=ping,
    )

    topology.cli("admin", "grant", IDS["runner_1"], "--roles", "client,runner")
    eventually(
        lambda: ping() == pong,
        90,
        "runner_2 accepts runner_1 again",
        observe=ping,
    )
