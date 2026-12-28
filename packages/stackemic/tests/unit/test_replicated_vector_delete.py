"""Scoped deletes of the replicated vector backend: a caller deletes only rows in its scope."""

from __future__ import annotations

import time
from contextlib import contextmanager
from types import SimpleNamespace
from typing import Any, Iterator
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool
from stackemic import tenant_scope
from stackemic.mesh.schema import VECTORS_TABLE
from stackemic.runtime.network.vectors import (
    ReplicatedVectorBackend,
    encode_payload,
    vector_row_id,
)

_INDEX = "net_docs"


class _Replica:
    def __init__(self) -> None:
        self.materialized: list[str] = []

    async def materialize(self, row_ids: Any) -> None:
        self.materialized.extend(row_ids)


class _Fixture:
    def __init__(self) -> None:
        self.engine = create_engine(
            "sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
        )
        VECTORS_TABLE.create(self.engine)
        self.replica = _Replica()
        self.local = AsyncMock()
        self.local.delete_vectors.return_value = 0
        self.runtime = SimpleNamespace(boundary=self._boundary, vector_replica=self.replica)
        self.backend = ReplicatedVectorBackend(self.local, self.runtime, frozenset({_INDEX}))

    @contextmanager
    def _boundary(self) -> Iterator[Session]:
        session = Session(self.engine)
        try:
            yield session
            session.commit()
        finally:
            session.close()

    def seed(self, key: str, tenant: str, *, deleted: bool = False) -> str:
        row_id = vector_row_id(_INDEX, key)
        with self._boundary() as session:
            session.execute(
                VECTORS_TABLE.insert().values(
                    id=row_id,
                    index_name=_INDEX,
                    key=key,
                    tenant=tenant,
                    payload=None if deleted else encode_payload({"key": key, "tenant_id": tenant}),
                    deleted=deleted,
                    updated_at=time.time(),
                )
            )
        return row_id

    def is_deleted(self, row_id: str) -> bool:
        with self._boundary() as session:
            return bool(
                session.execute(
                    select(VECTORS_TABLE.c.deleted).where(VECTORS_TABLE.c.id == row_id)
                ).scalar_one()
            )


@pytest.fixture
def net() -> _Fixture:
    return _Fixture()


async def test_a_delete_marks_every_row_of_the_scope_and_counts_them(net: _Fixture) -> None:
    ids = [net.seed(f"a-{index}", "tenant-a") for index in range(3)]

    with tenant_scope("tenant-a"):
        deleted = await net.backend.delete_vectors(
            _INDEX, [f"a-{index}" for index in range(3)], filters={"tenant_id": "tenant-a"}
        )

    assert deleted == 3
    assert all(net.is_deleted(row_id) for row_id in ids)
    assert sorted(net.replica.materialized) == sorted(ids)


async def test_a_row_outside_the_scope_is_neither_marked_nor_materialized(net: _Fixture) -> None:
    own = net.seed("own", "tenant-a")
    foreign = net.seed("foreign", "tenant-b")

    with tenant_scope("tenant-a"):
        deleted = await net.backend.delete_vectors(
            _INDEX, ["own", "foreign"], filters={"tenant_id": "tenant-a"}
        )

    assert deleted == 1
    assert net.is_deleted(own)
    assert not net.is_deleted(foreign)
    assert net.replica.materialized == [own]
    net.local.delete_vectors.assert_not_awaited()


async def test_a_key_that_no_replicated_row_names_is_deleted_from_the_local_index_in_scope(
    net: _Fixture,
) -> None:
    net.local.delete_vectors.return_value = 1

    with tenant_scope("tenant-a"):
        deleted = await net.backend.delete_vectors(
            _INDEX, ["only-local"], filters={"tenant_id": "tenant-a"}
        )

    assert deleted == 1
    net.local.delete_vectors.assert_awaited_once_with(
        _INDEX, ["only-local"], filters={"tenant_id": "tenant-a"}
    )


async def test_deleting_a_deleted_row_again_deletes_nothing(net: _Fixture) -> None:
    net.seed("gone", "tenant-a", deleted=True)

    with tenant_scope("tenant-a"):
        deleted = await net.backend.delete_vectors(
            _INDEX, ["gone"], filters={"tenant_id": "tenant-a"}
        )

    assert deleted == 0


async def test_a_delete_without_a_scope_marks_any_row(net: _Fixture) -> None:
    row_id = net.seed("any", "tenant-b")

    deleted = await net.backend.delete_vectors(_INDEX, ["any"])

    assert deleted == 1
    assert net.is_deleted(row_id)


async def test_an_index_without_a_network_scope_passes_the_scope_to_the_local_backend(
    net: _Fixture,
) -> None:
    net.local.delete_vectors.return_value = 2

    deleted = await net.backend.delete_vectors(
        "local_docs", ["a", "b"], filters={"tenant_id": "tenant-a"}
    )

    assert deleted == 2
    net.local.delete_vectors.assert_awaited_once_with(
        "local_docs", ["a", "b"], filters={"tenant_id": "tenant-a"}
    )
