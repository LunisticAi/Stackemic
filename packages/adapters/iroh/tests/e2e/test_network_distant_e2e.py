"""The node network between two machines on different networks, over the internet.

A local admin node (the Docker image of the Docker test, on a network with internet access) and a
remote node (``remote_node.py``, started with ``STACKEMIC_E2E_REMOTE_LAUNCH``) meet through the
public relay in ``STACKEMIC_E2E_RELAYS``. The test reports the path iroh selected and the round
trip time. It is skipped unless both variables are set.
"""

from __future__ import annotations

import json
import os
import shlex
import subprocess
import time
from typing import Any, Iterator

import pytest

from .harness import DISTANT_COMPOSE_FILE, Topology, docker_available, eventually, notes_hash

pytestmark = [pytest.mark.e2e, pytest.mark.distant]

RELAYS = os.environ.get("STACKEMIC_E2E_RELAYS", "")
LAUNCH = os.environ.get("STACKEMIC_E2E_REMOTE_LAUNCH", "")


@pytest.fixture(scope="module")
def admin() -> Iterator[Topology]:
    missing = [
        name
        for name, value in (
            ("STACKEMIC_E2E_RELAYS", RELAYS),
            ("STACKEMIC_E2E_REMOTE_LAUNCH", LAUNCH),
        )
        if not value
    ]
    if missing:
        pytest.skip(f"the distant test needs {', '.join(missing)}")
    reason = docker_available()
    if reason is not None:
        pytest.skip(f"Docker is not available: {reason}")
    value = Topology(compose_files=(DISTANT_COMPOSE_FILE,))
    value.environment["STACKEMIC_E2E_RELAYS"] = RELAYS
    try:
        value.build()
        value.up("admin")
        yield value
    finally:
        value.down()


def notes(admin: Topology) -> dict[str, dict[str, Any]]:
    return {note["id"]: note for note in admin.call("admin", "notes")}


def column(admin: Topology, ids: list[str], name: str) -> set[Any]:
    """The values of one column of the notes ``ids`` on the admin, from one read."""

    found = notes(admin)
    return {found.get(note, {}).get(name) for note in ids}


def test_two_machines_on_different_networks(admin: Topology) -> None:
    ticket = admin.invite("client,runner")
    remote_command = (
        "uv run --all-packages python -m packages.adapters.iroh.tests.e2e.remote_node "
        f"--ticket {shlex.quote(ticket)} --relays {shlex.quote(RELAYS)}"
    )
    launcher = subprocess.Popen(
        [*shlex.split(LAUNCH), remote_command],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    try:
        _run(admin, launcher)
    finally:
        if launcher.poll() is None:
            launcher.kill()


def _run(admin: Topology, launcher: subprocess.Popen[str]) -> None:
    own = admin.node_id("admin")
    view = eventually(
        lambda: next(
            (view for view in admin.views("admin").values() if view["state"] == "connected"),
            None,
        ),
        # A remote launcher may queue, synchronize the worktree, and install packages first.
        600,
        "the remote node connects to the admin",
        observe=lambda: admin.views("admin"),
    )
    remote = view["node_id"]
    view = eventually(
        lambda: (found := admin.views("admin")[remote])["rtt_ms"] is not None and found,
        60,
        "the session has a round trip time",
    )
    assert view["path"] in ("direct", "relay")
    print(f"\ndistant path={view['path']} rtt_ms={view['rtt_ms']}")

    # Peer calls, both ways: the answer of the remote call arrives as a replicated note.
    answer = admin.call("admin", "call", {"node": remote, "operation": "Control.whoami"})
    assert answer["data"]["node_id"] == remote and answer["data"]["caller"] == own
    whoami = eventually(
        lambda: notes(admin).get("remote-whoami"), 120, "the whoami note of the remote node"
    )
    assert json.loads(whoami["body"])["data"] == {
        "node_id": own,
        "caller": remote,
        "granted": ["client", "runner"],
    }

    # Routed jobs run on the remote runner.
    for index in range(3):
        job_id = admin.call("admin", "submit", {"tag": f"distant-job-{index}"})["job_id"]
        state = eventually(
            lambda: (
                (found := admin.call("admin", "job_status", {"job_id": job_id}))["state"]
                == "succeeded"
                and found
            ),
            180,
            f"distant job {index} succeeds",
        )
        assert state["node_id"] == remote

    # Replication both ways, with conflicting edits of the same ten notes.
    written = time.monotonic()
    ids = admin.call("admin", "write_notes", {"prefix": "distant-admin", "count": 100})["ids"]
    admin.call("admin", "edit_notes", {"notes": ids[:10], "title": "admin-title"})
    eventually(
        lambda: {f"distant-remote-{index:04d}" for index in range(100)} <= set(notes(admin)),
        180,
        "the 100 notes of the remote node arrive",
    )
    eventually(
        lambda: column(admin, ids[:10], "body") == {"remote-edit"},
        180,
        "the remote edits of the admin notes arrive",
    )
    round_trip = time.monotonic() - written
    print(f"distant replication round trip={round_trip:.1f}s")
    assert round_trip < 30.0
    assert column(admin, ids[:10], "title") == {"admin-title"}

    # Owner rule: the profile of the remote node is not the admin's to change.
    profiles = eventually(
        lambda: {row["name"]: row for row in admin.call("admin", "profiles")}.get("remote"),
        120,
        "the remote profile arrives",
    )
    assert admin.call("admin", "edit_profile", {"profile": profiles["id"], "bio": "x"}) == {
        "error": "replica_not_owner"
    }

    # Stop: the remote compares its notes with the admin's, reports, and is revoked.
    expected = notes_hash(admin.call("admin", "notes"), (None,))
    admin.call("admin", "write_note", {"title": "stop", "body": expected, "note": "control-stop"})
    checked = eventually(
        lambda: notes(admin).get("remote-checked"), 180, "the remote node reports its checks"
    )
    report = json.loads(checked["body"])
    assert report.get("notes_hash") is True, report
    admin.cli("admin", "revoke", remote, "--reason", "end of the distant test")
    output, _ = launcher.communicate(timeout=120)
    # The launcher names its remote job first (for example "job_id=..."); keep it.
    print("\n".join(line for line in output.splitlines() if "job_id=" in line))
    print(output[-4000:])
    assert launcher.returncode == 0, output[-4000:]
    summary = json.loads(
        next(line for line in reversed(output.splitlines()) if line.startswith("{"))
    )
    assert summary["ok"] is True, summary
