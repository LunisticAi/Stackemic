from __future__ import annotations

import pytest
from stackemic.runtime.serve.execution.lifecycle import handle_commit


@pytest.mark.asyncio
async def test_handle_commit_commits_mutating_methods() -> None:
    class DB:
        def __init__(self) -> None:
            self.committed = False

        def commit(self) -> None:
            self.committed = True

    db = DB()
    await handle_commit(db)
    assert db.committed is True
