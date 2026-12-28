from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest


@pytest.fixture
def fake_db() -> MagicMock:
    """Return a mock LanceDB database object with standard responses."""
    db = MagicMock()
    db.list_tables.return_value = SimpleNamespace(tables=["test_table"], page_token=None)
    db.open_table.return_value = MagicMock()
    return db


@pytest.fixture
def backend(fake_db: MagicMock):
    """Return a LanceDBVectorBackend with an injected fake database."""
    from stackemic.adapters.lancedb.backend import LanceDBVectorBackend

    return LanceDBVectorBackend(db=fake_db)
