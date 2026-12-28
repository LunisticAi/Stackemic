from __future__ import annotations

from pathlib import Path

import pytest
from stackemic.runtime.application_service.service import ServiceLock


def test_runtime_lock_rejects_hardlinked_file_without_mutating_victim(
    tmp_path: Path,
) -> None:
    victim = tmp_path / "production.sqlite3"
    victim.write_bytes(b"production-database-bytes")
    lock_path = tmp_path / "service.lock"
    lock_path.hardlink_to(victim)
    before = victim.read_bytes()

    with pytest.raises(RuntimeError, match="aliases"):
        ServiceLock(lock_path).acquire()

    assert victim.read_bytes() == before
    assert lock_path.read_bytes() == before
