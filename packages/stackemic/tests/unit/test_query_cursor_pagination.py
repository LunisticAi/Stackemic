"""Keyset pagination of SQLAlchemy statements with cursor_paginate."""

from __future__ import annotations

import asyncio
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from sqlalchemy import DateTime, Integer, Numeric, String, Uuid, create_engine, func, select
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column
from stackemic.errors import ValidationError
from stackemic.query import async_cursor_paginate, cursor_paginate
from stackemic.query.pagination import CursorPagination

BASE_TIME = datetime(2026, 1, 1, tzinfo=timezone.utc)


class _Base(DeclarativeBase):
    pass


class Attempt(_Base):
    __tablename__ = "keyset_attempts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    status: Mapped[str] = mapped_column(String)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    note: Mapped[str | None] = mapped_column(String, nullable=True)


class Payment(_Base):
    __tablename__ = "keyset_payments"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    amount: Mapped[Decimal] = mapped_column(Numeric(10, 2))


# Rows 1-3 share one timestamp and rows 5-6 share another, so the sort needs the id.
_ROWS = [
    (1, "done", 0),
    (2, "done", 0),
    (3, "open", 0),
    (4, "open", 1),
    (5, "done", 2),
    (6, "open", 2),
    (7, "done", 3),
]


def _attempts() -> list[Attempt]:
    return [
        Attempt(id=row_id, status=status, created_at=BASE_TIME + timedelta(minutes=minute))
        for row_id, status, minute in _ROWS
    ]


@pytest.fixture()
def session():
    engine = create_engine("sqlite:///:memory:")
    _Base.metadata.create_all(engine)
    with Session(engine) as db:
        db.add_all(_attempts())
        db.commit()
        yield db
    engine.dispose()


def _walk(statement, session, *, limit: int) -> list[list[int]]:
    pages: list[list[int]] = []
    cursor = None
    while True:
        result = cursor_paginate(statement, session=session, cursor=cursor, limit=limit)
        pages.append([item.id for item in result.items])
        assert result.has_more is (result.next_cursor is not None)
        if result.next_cursor is None:
            return pages
        cursor = result.next_cursor


def _newest_first(session: Session) -> list[int]:
    rows = session.scalars(select(Attempt).order_by(Attempt.created_at.desc(), Attempt.id.desc()))
    return [row.id for row in rows]


@pytest.mark.parametrize("limit", [1, 2, 3, 7, 10])
def test_a_newest_first_select_gives_each_row_once_in_order(session: Session, limit: int) -> None:
    statement = select(Attempt).order_by(Attempt.created_at.desc(), Attempt.id.desc())

    pages = _walk(statement, session, limit=limit)

    assert [row_id for page in pages for row_id in page] == [7, 6, 5, 4, 3, 2, 1]
    assert all(len(page) <= limit for page in pages)


def test_a_sort_that_is_not_unique_gets_the_primary_key_as_tie_breaker(session: Session) -> None:
    statement = select(Attempt).order_by(Attempt.created_at.desc())

    pages = _walk(statement, session, limit=1)

    assert [row_id for page in pages for row_id in page] == _newest_first(session)


def test_a_select_without_order_pages_by_primary_key(session: Session) -> None:
    pages = _walk(select(Attempt), session, limit=3)

    assert pages == [[1, 2, 3], [4, 5, 6], [7]]


def test_a_filtered_select_keeps_its_filter(session: Session) -> None:
    statement = select(Attempt).where(Attempt.status == "open").order_by(Attempt.created_at.desc())

    pages = _walk(statement, session, limit=2)

    assert pages == [[6, 4], [3]]


def test_mixed_sort_directions_page_in_the_statement_order(session: Session) -> None:
    statement = select(Attempt).order_by(Attempt.status.asc(), Attempt.created_at.desc())

    pages = _walk(statement, session, limit=2)

    assert [row_id for page in pages for row_id in page] == [7, 5, 2, 1, 6, 4, 3]


def test_a_legacy_query_keeps_the_caller_order(session: Session) -> None:
    query = session.query(Attempt).order_by(Attempt.created_at.desc(), Attempt.id.desc())

    first = cursor_paginate(query, limit=3)
    second = cursor_paginate(query, cursor=first.next_cursor, limit=3)

    assert [item.id for item in first.items] == [7, 6, 5]
    assert [item.id for item in second.items] == [4, 3, 2]


def test_the_previous_cursor_returns_the_page_before_in_the_same_order(session: Session) -> None:
    statement = select(Attempt).order_by(Attempt.created_at.desc(), Attempt.id.desc())
    first = cursor_paginate(statement, session=session, limit=3)
    second = cursor_paginate(statement, session=session, cursor=first.next_cursor, limit=3)
    third = cursor_paginate(statement, session=session, cursor=second.next_cursor, limit=3)

    back = cursor_paginate(statement, session=session, cursor=third.prev_cursor, limit=3)
    start = cursor_paginate(statement, session=session, cursor=back.prev_cursor, limit=3)

    assert first.prev_cursor is None
    assert [item.id for item in third.items] == [1]
    assert [item.id for item in back.items] == [4, 3, 2]
    assert back.has_more is True
    assert back.next_cursor is not None and back.prev_cursor is not None
    assert [item.id for item in start.items] == [7, 6, 5]
    assert start.prev_cursor is None
    assert start.has_more is True
    assert (
        cursor_paginate(statement, session=session, cursor=start.next_cursor, limit=3).items
        == back.items
    )


def test_rows_added_before_the_cursor_do_not_shift_the_next_page(session: Session) -> None:
    statement = select(Attempt).order_by(Attempt.created_at.desc(), Attempt.id.desc())
    first = cursor_paginate(statement, session=session, limit=3)
    session.add(Attempt(id=8, status="open", created_at=BASE_TIME + timedelta(minutes=9)))
    session.commit()

    second = cursor_paginate(statement, session=session, cursor=first.next_cursor, limit=3)

    assert [item.id for item in second.items] == [4, 3, 2]


def test_a_cursor_of_another_sort_is_refused(session: Session) -> None:
    newest = select(Attempt).order_by(Attempt.created_at.desc())
    cursor = cursor_paginate(newest, session=session, limit=2).next_cursor

    with pytest.raises(ValidationError) as refused:
        cursor_paginate(
            select(Attempt).order_by(Attempt.status), session=session, cursor=cursor, limit=2
        )

    assert refused.value.code == "invalid_cursor"


@pytest.mark.parametrize(
    "values",
    [
        {"value": 5},
        {"offset": 3},
        {"keys": ["keyset_attempts.id asc"], "after": [1, 2]},
        {"keys": ["keyset_attempts.id asc"], "after": [{"t": "datetime", "v": "nope"}]},
        {"keys": ["keyset_attempts.id asc"], "after": [{"t": "unknown", "v": "1"}]},
        {"keys": ["keyset_attempts.id asc"], "after": [1], "before": [1]},
    ],
)
def test_a_tampered_cursor_is_refused(session: Session, values: dict) -> None:
    cursor = CursorPagination.encode_cursor(values)

    with pytest.raises(ValidationError) as refused:
        cursor_paginate(select(Attempt), session=session, cursor=cursor, limit=2)

    assert refused.value.code == "invalid_cursor"


def test_a_select_needs_a_sync_session(session: Session) -> None:
    with pytest.raises(TypeError, match="session is required"):
        cursor_paginate(select(Attempt), limit=2)


def test_a_sort_by_an_expression_is_refused(session: Session) -> None:
    statement = select(Attempt).order_by(func.lower(Attempt.status))

    with pytest.raises(TypeError, match="sorts only by columns"):
        cursor_paginate(statement, session=session, limit=2)


def test_a_statement_with_an_offset_is_refused(session: Session) -> None:
    with pytest.raises(TypeError, match="offset"):
        cursor_paginate(select(Attempt).offset(2), session=session, limit=2)


def test_a_null_sort_value_is_refused(session: Session) -> None:
    session.add(Attempt(id=9, status="open", created_at=BASE_TIME, note=None))
    session.commit()
    statement = select(Attempt).order_by(Attempt.note, Attempt.id)

    with pytest.raises(ValueError, match="NULL"):
        cursor_paginate(statement, session=session, limit=2)


def test_decimal_and_uuid_sort_values_round_trip() -> None:
    engine = create_engine("sqlite:///:memory:")
    _Base.metadata.create_all(engine)
    ids = sorted(uuid.uuid4() for _ in range(5))
    with Session(engine) as db:
        db.add_all(Payment(id=pid, amount=Decimal("1.50")) for pid in ids)
        db.commit()
        statement = select(Payment).order_by(Payment.amount.desc(), Payment.id)
        seen: list[uuid.UUID] = []
        cursor = None
        while True:
            result = cursor_paginate(statement, session=db, cursor=cursor, limit=2)
            seen.extend(item.id for item in result.items)
            if result.next_cursor is None:
                break
            cursor = result.next_cursor
    engine.dispose()

    assert seen == ids


def test_the_async_variant_pages_like_the_sync_one(tmp_path) -> None:
    async def run() -> list[int]:
        engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'keyset.db'}")
        async with engine.begin() as connection:
            await connection.run_sync(_Base.metadata.create_all)
        seen: list[int] = []
        async with AsyncSession(engine) as db:
            db.add_all(_attempts())
            await db.commit()
            statement = select(Attempt).order_by(Attempt.created_at.desc(), Attempt.id.desc())
            cursor = None
            while True:
                result = await async_cursor_paginate(statement, session=db, cursor=cursor, limit=2)
                seen.extend(item.id for item in result.items)
                if result.next_cursor is None:
                    break
                cursor = result.next_cursor
            with pytest.raises(TypeError, match="async_cursor_paginate"):
                cursor_paginate(statement, session=db, limit=2)
        await engine.dispose()
        return seen

    assert asyncio.run(run()) == [7, 6, 5, 4, 3, 2, 1]
