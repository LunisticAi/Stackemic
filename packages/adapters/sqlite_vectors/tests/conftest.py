from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from stackemic.adapters.sqlite_vectors.backend import SQLiteVectorBackend


@pytest.fixture
def backend(tmp_path: Path) -> Iterator[SQLiteVectorBackend]:
    store = SQLiteVectorBackend(tmp_path / "vectors.db")
    yield store
    store.close()
