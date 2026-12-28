from __future__ import annotations

import asyncio

from stackemic.runtime.serve.execution.lifecycle import handle_commit


def test_handle_commit_commits_a_sync_db() -> None:
    class DB:
        def __init__(self) -> None:
            self.committed = False

        def commit(self) -> None:
            self.committed = True

    db = DB()
    asyncio.get_event_loop().run_until_complete(handle_commit(db))
    assert db.committed is True


def test_handle_commit_awaits_an_async_db() -> None:
    class AsyncDB:
        def __init__(self) -> None:
            self.committed = False

        async def commit(self) -> None:
            self.committed = True

    db = AsyncDB()
    asyncio.get_event_loop().run_until_complete(handle_commit(db))
    assert db.committed is True


def test_handle_commit_ignores_none_and_missing_commit() -> None:
    class NoCommit:
        pass

    asyncio.get_event_loop().run_until_complete(handle_commit(None))
    asyncio.get_event_loop().run_until_complete(handle_commit(NoCommit()))
