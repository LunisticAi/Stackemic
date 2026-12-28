"""The notice that a node sends to its peers after a commit.

A node that wrote or applied a change tells the peers of its view the end position of each lane of
its log. The notice carries positions only; the peer pulls the data with ``repl.pull``. A lost
notice costs nothing but time: the repair round of the peer reads the log anyway.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any

from sqlalchemy import func, select

from stackemic.mesh.schema import CHANGES_TABLE, NETWORK_STATE_TABLE

from ..rpc import request

if TYPE_CHECKING:
    from ..rpc import PeerSession
    from ..runtime import NetworkRuntime

logger = logging.getLogger("stackemic.network")

# Pokes that arrive within this time send one notice to each peer.
NUDGE_DEBOUNCE_SECONDS = 0.03
# A peer that does not answer a notice in this time gets none for this poke.
NUDGE_TIMEOUT_SECONDS = 2.0


class ChangeNotifier:
    """Debounces the commits of this node into one ``repl.nudge`` per peer."""

    def __init__(self, runtime: "NetworkRuntime") -> None:
        self._runtime = runtime
        self._timer: asyncio.TimerHandle | None = None
        self._sending: set[str] = set()
        self._again: set[str] = set()
        self._tasks: set[asyncio.Task[None]] = set()

    def poke(self) -> None:
        """Tell the notifier that the log has a new change. It is safe from any thread, and it
        does nothing while the node network does not run."""

        loop = self._runtime._loop
        if loop is None:
            return
        try:
            loop.call_soon_threadsafe(self._arm)
        except RuntimeError:  # the loop closed
            return

    async def close(self) -> None:
        """Cancel the pending notice and the notices that are on their way."""

        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        tasks = tuple(self._tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    def _arm(self) -> None:
        loop = self._runtime._loop
        if loop is None or self._timer is not None:
            return
        self._timer = loop.call_later(NUDGE_DEBOUNCE_SECONDS, self._fire)

    def _fire(self) -> None:
        self._timer = None
        loop = self._runtime._loop
        if loop is None:
            return
        for session in self._runtime.peers.view_sessions():
            peer = session.node_id
            if peer in self._sending:
                # A notice to this peer is on its way; it carries older positions, so send again.
                self._again.add(peer)
                continue
            self._sending.add(peer)
            task = loop.create_task(self._send(session))
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)

    def _read_ends(self) -> dict[str, Any]:
        """The epoch of the log and the end position of each lane."""

        with self._runtime.session() as connection:
            epoch = connection.execute(
                select(NETWORK_STATE_TABLE.c.log_epoch).where(
                    NETWORK_STATE_TABLE.c.node_id == self._runtime.node_id
                )
            ).scalar_one_or_none()
            ends = dict(
                connection.execute(
                    select(CHANGES_TABLE.c.lane, func.max(CHANGES_TABLE.c.log_position)).group_by(
                        CHANGES_TABLE.c.lane
                    )
                ).all()
            )
        return {
            "epoch": epoch,
            "live": int(ends.get("live") or 0),
            "bulk": int(ends.get("bulk") or 0),
        }

    async def _send(self, session: "PeerSession") -> None:
        peer = session.node_id
        runtime = self._runtime
        try:
            while True:
                self._again.discard(peer)
                body = await asyncio.to_thread(self._read_ends)
                if body["epoch"] is None:
                    return
                await request(
                    session.connection,
                    "repl.nudge",
                    body,
                    max_bytes=runtime.config.max_message_bytes,
                    timeout=NUDGE_TIMEOUT_SECONDS,
                )
                if peer not in self._again:
                    return
        except asyncio.CancelledError:
            raise
        except Exception as error:
            logger.debug("replication notice to %s failed: %s", peer, error)
        finally:
            self._sending.discard(peer)
            self._again.discard(peer)


__all__ = ["NUDGE_DEBOUNCE_SECONDS", "NUDGE_TIMEOUT_SECONDS", "ChangeNotifier"]
