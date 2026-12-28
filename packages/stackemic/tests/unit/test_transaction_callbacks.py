from __future__ import annotations

import pytest
from stackemic.runtime.serve.context_services.transactions import TransactionCallbacks


def test_sync_callbacks_finalize_fifo_and_reopen_for_next_commit() -> None:
    callbacks = TransactionCallbacks()
    events: list[str] = []

    callbacks.before_commit(events.append, "first")
    callbacks.before_commit(events.append, "second")
    callbacks.run_sync()
    callbacks.before_commit(events.append, "next")
    callbacks.run_sync()

    assert events == ["first", "second", "next"]
    assert len(callbacks) == 0


@pytest.mark.asyncio
async def test_async_callbacks_finalize_fifo_and_reopen_for_next_commit() -> None:
    callbacks = TransactionCallbacks()
    events: list[str] = []

    async def record(value: str) -> None:
        events.append(value)

    callbacks.before_commit(record, "async")
    await callbacks.run()
    callbacks.before_commit(events.append, "sync")
    await callbacks.run()

    assert events == ["async", "sync"]


def test_sync_finalization_rejects_async_callbacks_before_the_commit_boundary() -> None:
    callbacks = TransactionCallbacks()

    async def async_callback() -> None:
        return None

    callbacks.before_commit(async_callback)

    with pytest.raises(RuntimeError, match="awaited commit"):
        callbacks.run_sync()

    with pytest.raises(RuntimeError, match="cannot be added"):
        callbacks.before_commit(lambda: None)
