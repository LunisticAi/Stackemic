"""Module-level values stay single and unique under parallel threads."""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable

import pytest
from stackemic import BaseModel
from stackemic.core.stacks.artefact import Artefact
from stackemic.runtime.serve.live import hotswaps
from stackemic.websocket import manager

_THREADS = 16
_ROUNDS = 50


def _together(call: Callable[[], Any]) -> list[Any]:
    barrier = threading.Barrier(_THREADS, timeout=20)

    def run() -> Any:
        barrier.wait()
        return call()

    with ThreadPoolExecutor(max_workers=_THREADS) as pool:
        futures = [pool.submit(run) for _ in range(_THREADS)]
        return [future.result(timeout=60) for future in futures]


@pytest.mark.parametrize(
    ("module", "name", "read"),
    (
        (hotswaps, "_HOTSWAP_TABLE", hotswaps._hotswap_metadata_table),
        (manager, "_default_manager", manager.get_manager),
    ),
    ids=("hotswap_table", "websocket_manager"),
)
def test_lazy_value_is_built_once(
    monkeypatch: pytest.MonkeyPatch, module: Any, name: str, read: Callable[[], Any]
) -> None:
    for _ in range(_ROUNDS):
        monkeypatch.setattr(module, name, None)
        values = _together(read)
        assert len({id(value) for value in values}) == 1


def test_artefact_ids_are_unique() -> None:
    def build() -> int:
        return Artefact(BaseModel).__stackemic_artefact__["artefact_id"]

    ids = [value for _ in range(_ROUNDS) for value in _together(build)]
    assert len(set(ids)) == len(ids)
