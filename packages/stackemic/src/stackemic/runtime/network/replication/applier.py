"""The one applier of a node: it applies the pulled changes, live work first.

Every pulled batch goes through ``ReplicationApplier.submit``; no other code applies pulled
changes. There are two queues, one per lane. The worker takes a live item first, unless
``LIVE_WEIGHT`` live items ran in a row and a bulk item waits. A bulk item is applied in short
slices that end between transactions, and a live item that arrives waits for one slice at most.
The cursor of a bulk item moves with its last slice, so a crash in the middle re-reads the item.

After a change applies, the worker retries the quarantine at once: the change may be the parent
that a waiting row needs. It also tells the notifier, so that the peers that this node serves
learn about the change without waiting for their next round.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections import deque
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from stackemic.mesh.schema import NETWORK_REVOCATIONS_TABLE

from .apply import ApplyResult, apply_batch, retry_quarantine
from .cursors import Cursor

if TYPE_CHECKING:
    from ..runtime import NetworkRuntime

logger = logging.getLogger("stackemic.network")

LIVE_LANE = "live"
BULK_LANE = "bulk"

# This many live items run in a row before a waiting bulk item gets a slice.
LIVE_WEIGHT = 4

# A bulk slice starts with this many changes (it ends at the next transaction boundary). A slice
# that takes longer than ``BULK_SLICE_SECONDS`` halves the size, and one that takes less than half
# of it doubles the size, between ``MIN_SLICE_CHANGES`` and the size of the item.
BULK_SLICE_CHANGES = 64
BULK_SLICE_SECONDS = 0.02
MIN_SLICE_CHANGES = 8

# One apply may free many waiting rows; the quarantine is retried until a round applies nothing,
# at most this many times in a row.
MAX_RETRY_ROUNDS = 4


@dataclass
class _Item:
    changes: list[dict[str, Any]]
    cursor: Cursor | None
    future: "asyncio.Future[ApplyResult]"
    retry: bool = False
    total: int = 0
    result: ApplyResult = field(default_factory=ApplyResult)


def _group(change: dict[str, Any]) -> tuple[Any, Any]:
    return change.get("origin_node"), change.get("txn")


def _slice_end(changes: list[dict[str, Any]], size: int) -> int:
    """The end of the first slice of ``changes``: about ``size`` changes, up to a transaction end."""

    end = min(size, len(changes))
    while end < len(changes) and _group(changes[end]) == _group(changes[end - 1]):
        end += 1
    return end


class ReplicationApplier:
    """Applies pulled changes: live work first, bulk work in short slices."""

    def __init__(self, runtime: "NetworkRuntime") -> None:
        self._runtime = runtime
        self._queues: dict[str, deque[_Item]] = {LIVE_LANE: deque(), BULK_LANE: deque()}
        self._wake = asyncio.Event()
        self._live_run = 0
        self._slice = BULK_SLICE_CHANGES

    # ------------------------------------------------------------------ queueing

    async def submit(
        self, lane: str, changes: list[dict[str, Any]], cursor: Cursor | None
    ) -> ApplyResult:
        """Queue ``changes`` of ``lane``; the result comes when the last of them is applied."""

        item = _Item(changes, cursor, asyncio.get_running_loop().create_future())
        item.total = len(changes)
        self._queues[lane].append(item)
        self._wake.set()
        return await item.future

    async def retry(self) -> None:
        """Retry the quarantined changes that are due, as a live item."""

        item = _Item([], None, asyncio.get_running_loop().create_future(), retry=True)
        self._queues[LIVE_LANE].append(item)
        self._wake.set()
        await item.future

    # ------------------------------------------------------------------ worker

    async def run(self) -> None:
        try:
            while True:
                lane = self._next_lane()
                if lane is None:
                    self._wake.clear()
                    await self._wake.wait()
                    continue
                await self._step(lane)
        finally:
            for queue in self._queues.values():
                while queue:
                    queue.popleft().future.cancel()

    def _next_lane(self) -> str | None:
        live, bulk = self._queues[LIVE_LANE], self._queues[BULK_LANE]
        if not bulk:
            # The weight counts live items that ran while bulk work waited.
            self._live_run = 0
        if live and not (bulk and self._live_run >= LIVE_WEIGHT):
            self._live_run += 1
            return LIVE_LANE
        if bulk:
            self._live_run = 0
            return BULK_LANE
        return None

    async def _step(self, lane: str) -> None:
        queue = self._queues[lane]
        item = queue[0]
        try:
            if lane == LIVE_LANE:
                queue.popleft()
                result = await self._apply_item(item)
                self._finish(item, result)
            else:
                await self._bulk_slice(item)
        except asyncio.CancelledError:
            raise
        except Exception as error:
            if queue and queue[0] is item:
                queue.popleft()
            if not item.future.done():
                item.future.set_exception(error)

    async def _apply_item(self, item: _Item) -> ApplyResult:
        runtime = self._runtime
        if item.retry:
            result = await asyncio.to_thread(retry_quarantine, runtime)
        else:
            result = await asyncio.to_thread(apply_batch, runtime, item.changes, cursor=item.cursor)
        return await self._after(result)

    async def _bulk_slice(self, item: _Item) -> None:
        """Apply the next slice of the bulk item at the head of the queue."""

        queue = self._queues[BULK_LANE]
        if not item.changes:
            # An empty batch only moves the cursor.
            queue.popleft()
            self._finish(item, await self._apply_item(item))
            return
        end = _slice_end(item.changes, self._slice)
        first, remaining = item.changes[:end], item.changes[end:]
        last = not remaining
        started = time.monotonic()
        result = await asyncio.to_thread(
            apply_batch,
            self._runtime,
            first,
            cursor=item.cursor if last else None,
        )
        self._resize(time.monotonic() - started, item.total)
        item.result += await self._after(result)
        item.changes = remaining
        if last:
            queue.popleft()
            if not item.future.done():
                item.future.set_result(item.result)

    def _resize(self, elapsed: float, item_size: int) -> None:
        if elapsed > BULK_SLICE_SECONDS:
            self._slice = max(MIN_SLICE_CHANGES, self._slice // 2)
        elif elapsed < BULK_SLICE_SECONDS / 2:
            self._slice = max(MIN_SLICE_CHANGES, min(self._slice * 2, max(item_size, 1)))

    def _finish(self, item: _Item, result: ApplyResult) -> None:
        if not item.future.done():
            item.future.set_result(result)

    async def _after(self, result: ApplyResult) -> ApplyResult:
        """Give an apply result to the hooks, retry the quarantine, and tell the notifier."""

        runtime = self._runtime
        runtime.changes_applied(result.changes)
        runtime.report_waiting(result.waiting)
        await _refresh_revocations_after(runtime, result.changes)
        total = result
        applied = result.applied
        rounds = 0
        while applied and rounds < MAX_RETRY_ROUNDS:
            rounds += 1
            try:
                retried = await asyncio.to_thread(retry_quarantine, runtime)
            except Exception:
                logger.warning("retrying quarantined changes failed", exc_info=True)
                break
            runtime.changes_applied(retried.changes)
            runtime.report_waiting(retried.waiting)
            await _refresh_revocations_after(runtime, retried.changes)
            total += retried
            applied = retried.applied
        if total.applied:
            runtime.replication.notifier.poke()
        return total


async def _refresh_revocations_after(runtime: "NetworkRuntime", changes: Any) -> None:
    """Read the revocation list again, and close the sessions it ends, when an applied batch holds a revocation."""

    if any(change.table == NETWORK_REVOCATIONS_TABLE.name for change in changes):
        await asyncio.to_thread(runtime.refresh_revocations)
        await runtime.peers.close_revoked()


__all__ = [
    "BULK_LANE",
    "BULK_SLICE_CHANGES",
    "BULK_SLICE_SECONDS",
    "LIVE_LANE",
    "LIVE_WEIGHT",
    "MIN_SLICE_CHANGES",
    "ReplicationApplier",
]
