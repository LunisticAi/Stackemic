"""Sixty nodes in one process: bounded sessions, gossiped membership, and replication."""

from __future__ import annotations

import pytest

pytest.importorskip("cryptography")

from sqlalchemy import func, select
from stackemic.mesh import LocalNetwork

from ._network_helpers import (
    NetNote,
    eventually,
    introduce,
    make_app,
    make_network,
    new_network_seed,
    provision,
    start_node,
    state_of,
    stop_node,
)

pytestmark = [pytest.mark.slow, pytest.mark.integration]

# A machine with four cores needs more than two minutes when it also measures coverage.
CONVERGENCE_SECONDS = 300.0
NODES = 60
VIEW = 4
OPEN_FILES = 4096


@pytest.fixture(autouse=True)
def _enough_open_files():
    """Sixty databases in one process need more than the 256 files that macOS allows."""
    resource = pytest.importorskip("resource")
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    if soft != resource.RLIM_INFINITY and soft < OPEN_FILES:
        wanted = OPEN_FILES if hard == resource.RLIM_INFINITY else min(OPEN_FILES, hard)
        resource.setrlimit(resource.RLIMIT_NOFILE, (wanted, hard))
    yield
    resource.setrlimit(resource.RLIMIT_NOFILE, (soft, hard))


def targets(app) -> set[str]:
    return {view.node_id for view in app.network.peers.nodes() if view.view}


def note_count(app) -> int:
    with app.database_runtime.session_local() as session:
        return session.execute(select(func.count()).select_from(NetNote)).scalar_one()


def write_note(app, title: str) -> None:
    with app.database_runtime.session_local() as session:
        session.add(NetNote(title=title))
        session.commit()


def describe(apps) -> str:
    """Why the views do not hold yet: counts of nodes by problem."""

    node_ids = {app.network.node_id for app in apps}
    wrong_targets = no_session = too_many = 0
    states: dict[str, int] = {}
    for app in apps:
        peers = app.network.peers
        sessions = {s.node_id: s for s in peers.sessions()}
        chosen = targets(app)
        wrong_targets += len(chosen) != VIEW
        no_session += not chosen <= sessions.keys()
        too_many += (
            len(
                [
                    s
                    for s in sessions.values()
                    if s.purpose == "view" and s.dialer != app.network.node_id
                ]
            )
            > 2 * VIEW
        )
        for other in node_ids - {app.network.node_id}:
            state = state_of(app, other)
            states[str(state)] = states.get(str(state), 0) + 1
    return (
        f"wrong target count: {wrong_targets}, target without session: {no_session}, "
        f"too many inbound views: {too_many}, states: {states}"
    )


def describe_notes(apps) -> str:
    """Which nodes miss notes, and how many each one misses."""

    missing = {app.network.node_id[:8]: NODES - note_count(app) for app in apps}
    return f"nodes that miss notes: { {node: count for node, count in missing.items() if count} }"


def views_hold(apps) -> bool:
    node_ids = {app.network.node_id for app in apps}
    for app in apps:
        peers = app.network.peers
        sessions = {s.node_id: s for s in peers.sessions()}
        chosen = targets(app)
        if len(chosen) != VIEW or not chosen <= sessions.keys() or not chosen <= node_ids:
            return False
        inbound = [
            s for s in sessions.values() if s.purpose == "view" and s.dialer != app.network.node_id
        ]
        if len(inbound) > 2 * VIEW:
            return False
        for other in node_ids - {app.network.node_id}:
            if state_of(app, other) not in ("connected", "alive"):
                return False
    return True


async def test_sixty_nodes_converge_with_bounded_sessions(tmp_path):
    local = LocalNetwork()
    seed = new_network_seed()
    apps = [
        make_app(
            tmp_path,
            f"n{index:02d}",
            app_name="scale",
            network=make_network(
                local,
                roles=("runner",),
                view_size=VIEW,
                # Sixty nodes share one event loop. With faster heartbeats, a small machine sends
                # them late, and the nodes suspect each other without end.
                heartbeat_interval_seconds=1.0,
                sync_interval_seconds=1.0,
                suspect_after_missed_heartbeats=10,
                dead_after_seconds=30.0,
                claim_lease_seconds=5.0,
                scopes={NetNote: "multi_writer"},
            ),
        )
        for index in range(NODES)
    ]
    for app in apps:
        provision(app, seed)
    # Each node knows its ring neighbours and the first node, as a join would teach it.
    for index, app in enumerate(apps):
        for other in {apps[index - 1], apps[(index + 1) % NODES], apps[0]}:
            if other is not app:
                introduce(app, other)
    started = []
    try:
        for app in apps:
            await start_node(app)
            started.append(app)

        try:
            await eventually(lambda: views_hold(apps), timeout=CONVERGENCE_SECONDS, interval=0.25)
        except AssertionError as error:
            raise AssertionError(describe(apps)) from error

        for index, app in enumerate(apps):
            write_note(app, f"note-{index}")
        try:
            await eventually(
                lambda: all(note_count(app) == NODES for app in apps),
                timeout=CONVERGENCE_SECONDS,
                interval=0.25,
            )
        except AssertionError as error:
            raise AssertionError(f"{describe_notes(apps)}; {describe(apps)}") from error
        stopped = apps[10:20]
        for app in stopped:
            await stop_node(app)
            started.remove(app)
        alive = [app for app in apps if app not in stopped]
        gone = {app.network.node_id for app in stopped}
        await eventually(
            lambda: all(len(targets(app)) == VIEW and not targets(app) & gone for app in alive),
            timeout=CONVERGENCE_SECONDS,
            interval=0.25,
        )
        write_note(alive[0], "after the loss")
        await eventually(
            lambda: all(note_count(app) == NODES + 1 for app in alive),
            timeout=CONVERGENCE_SECONDS,
            interval=0.25,
        )
    finally:
        for app in started:
            await stop_node(app)
