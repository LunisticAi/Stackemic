"""LanceDB in several processes: what one process commits, the others find."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from packages.stackemic.tests.integration._vector_worker_scenarios import SCENARIOS, run_scenario


@pytest.mark.parametrize("scenario", SCENARIOS, ids=lambda item: item.__name__.strip("_"))
def test_vectors_in_workers(
    scenario: Callable[[Any], None], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_scenario(
        scenario,
        tmp_path,
        monkeypatch,
        backend_import="from stackemic.adapters.lancedb import LanceDB",
        backend='LanceDB(uri=str(HERE / "lance"))',
    )
