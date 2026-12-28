"""The applier: live work first, bulk work in slices that end between transactions."""

from __future__ import annotations

import asyncio
import threading
import time
from types import SimpleNamespace
from typing import Any

import pytest
from stackemic.runtime.network.replication import applier as applier_module
from stackemic.runtime.network.replication.applier import (
    LIVE_WEIGHT,
    ReplicationApplier,
)
from stackemic.runtime.network.replication.apply import ApplyResult
from stackemic.runtime.network.replication.cursors import Cursor

CURSOR = Cursor("p" * 64, "bulk", "e", 9, None, "d")


def change(tag: str, txn: int = 1) -> dict[str, Any]:
    return {"origin_node": "o", "origin_seq": txn, "txn": txn, "tag": tag}


class Fixture:
    def __init__(self, monkeypatch: pytest.MonkeyPatch, *, delay: float = 0.0, applied: int = 1):
        self.calls: list[tuple[list[str], Cursor | None]] = []
        self.retries = 0
        self.pokes = 0
        self.hooked: list[Any] = []
        self.reported: list[Any] = []
        self.waits: tuple[tuple[str, str, str], ...] = ()
        self.retry_waits: tuple[tuple[str, str, str], ...] = ()
        self.delay = delay
        self.applied = applied
        self.lock = threading.Lock()
        notifier = SimpleNamespace(poke=self._poke)
        self.runtime = SimpleNamespace(
            changes_applied=self.hooked.append,
            report_waiting=self.reported.append,
            replication=SimpleNamespace(notifier=notifier),
        )
        monkeypatch.setattr(applier_module, "apply_batch", self._apply)
        monkeypatch.setattr(applier_module, "retry_quarantine", self._retry)
        self.applier = ReplicationApplier(self.runtime)

    def _poke(self) -> None:
        self.pokes += 1

    def _apply(self, runtime, changes, *, cursor=None):
        time.sleep(self.delay)
        with self.lock:
            self.calls.append(([item["tag"] for item in changes], cursor))
        return ApplyResult(applied=self.applied if changes else 0, waiting=self.waits)

    def _retry(self, runtime):
        self.retries += 1
        return ApplyResult(waiting=self.retry_waits)

    def tags(self) -> list[list[str]]:
        return [tags for tags, _ in self.calls]


async def drain(*tasks: asyncio.Task[Any]) -> None:
    await asyncio.wait_for(asyncio.gather(*tasks), 10)


async def test_earlier_live_items_without_waiting_bulk_do_not_delay_the_next_live_item(
    monkeypatch,
) -> None:
    fixture = Fixture(monkeypatch)
    worker = asyncio.create_task(fixture.applier.run())
    try:
        for n in range(LIVE_WEIGHT + 1):
            await asyncio.wait_for(fixture.applier.submit("live", [change(f"early{n}")], None), 10)
        fixture.delay = 0.05
        bulk = asyncio.create_task(fixture.applier.submit("bulk", [change("bulk")], None))
        live = asyncio.create_task(fixture.applier.submit("live", [change("live")], None))
        await drain(bulk, live)
    finally:
        worker.cancel()
    assert [tags[0] for tags in fixture.tags()][-2:] == ["live", "bulk"]


async def test_live_items_run_before_waiting_bulk_items(monkeypatch) -> None:
    fixture = Fixture(monkeypatch)
    bulk = asyncio.create_task(fixture.applier.submit("bulk", [change("bulk")], None))
    live = asyncio.create_task(fixture.applier.submit("live", [change("live")], None))
    await asyncio.sleep(0)
    worker = asyncio.create_task(fixture.applier.run())
    try:
        await drain(bulk, live)
    finally:
        worker.cancel()
    assert fixture.tags() == [["live"], ["bulk"]]


async def test_bulk_items_run_after_four_live_items_in_a_row(monkeypatch) -> None:
    fixture = Fixture(monkeypatch)
    live = [
        asyncio.create_task(fixture.applier.submit("live", [change(f"live{n}")], None))
        for n in range(LIVE_WEIGHT + 2)
    ]
    bulk = asyncio.create_task(fixture.applier.submit("bulk", [change("bulk")], None))
    await asyncio.sleep(0)
    worker = asyncio.create_task(fixture.applier.run())
    try:
        await drain(*live, bulk)
    finally:
        worker.cancel()
    order = [tags[0] for tags in fixture.tags()]
    assert order == [f"live{n}" for n in range(LIVE_WEIGHT)] + ["bulk", "live4", "live5"]


async def test_a_bulk_item_is_split_on_transaction_boundaries_and_stores_the_cursor_last(
    monkeypatch,
) -> None:
    fixture = Fixture(monkeypatch)
    fixture.applier._slice = 25
    changes = [change(f"c{index}", txn=index // 10 + 1) for index in range(200)]
    worker = asyncio.create_task(fixture.applier.run())
    try:
        result = await asyncio.wait_for(fixture.applier.submit("bulk", changes, CURSOR), 10)
    finally:
        worker.cancel()
    assert result.applied == len(fixture.calls)
    assert len(fixture.calls) > 1
    for tags, _ in fixture.calls:
        assert len(tags) % 10 == 0
    assert [tag for tags in fixture.tags() for tag in tags] == [f"c{n}" for n in range(200)]
    assert [cursor for _, cursor in fixture.calls[:-1]] == [None] * (len(fixture.calls) - 1)
    assert fixture.calls[-1][1] == CURSOR


async def test_a_live_item_runs_between_two_bulk_slices(monkeypatch) -> None:
    fixture = Fixture(monkeypatch, delay=0.03)
    fixture.applier._slice = 8
    changes = [change(f"c{index}", txn=index + 1) for index in range(80)]
    worker = asyncio.create_task(fixture.applier.run())
    try:
        bulk = asyncio.create_task(fixture.applier.submit("bulk", changes, CURSOR))
        while not fixture.calls:
            await asyncio.sleep(0.001)
        live = asyncio.create_task(fixture.applier.submit("live", [change("live")], None))
        await drain(bulk, live)
    finally:
        worker.cancel()
    order = fixture.tags()
    position = order.index(["live"])
    assert 0 < position < len(order) - 1


async def test_a_successful_apply_retries_the_quarantine_and_pokes_the_notifier(
    monkeypatch,
) -> None:
    fixture = Fixture(monkeypatch)
    fixture.waits = (("origin", "table", "integrity"),)
    fixture.retry_waits = (("origin", "table", "awaiting_insert"),)
    worker = asyncio.create_task(fixture.applier.run())
    try:
        result = await asyncio.wait_for(fixture.applier.submit("live", [change("live")], None), 10)
    finally:
        worker.cancel()
    assert result.applied == 1
    assert fixture.retries == 1
    assert fixture.pokes == 1
    assert len(fixture.hooked) == 2
    # The changes that start to wait, in the apply and in its retry, are reported.
    assert fixture.reported == [fixture.waits, fixture.retry_waits]
