from __future__ import annotations

import pytest
from sqlalchemy import Integer, String, create_engine, literal, select
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column
from stackemic.query import pagination
from stackemic.query.pagination import paginate


class Base(DeclarativeBase):
    pass


class Item(Base):
    __tablename__ = "pagination_items"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String)


def _seed(session: Session, count: int = 5) -> None:
    session.add_all(Item(id=index, name=f"item-{index}") for index in range(1, count + 1))
    session.commit()


@pytest.fixture
def session() -> Session:
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as database_session:
        yield database_session
    engine.dispose()


@pytest.mark.integration
def test_paginate_select_returns_total_and_requested_offset(session: Session) -> None:
    _seed(session)

    result = paginate(select(Item).order_by(Item.id), session=session, page=2, per_page=2)

    assert [item.id for item in result.items] == [3, 4]
    assert result.total == 5
    assert result.pages == 3
    assert result.has_next is True
    assert result.has_prev is True


@pytest.mark.integration
def test_paginate_select_uses_custom_count_query(session: Session) -> None:
    _seed(session)

    result = paginate(
        select(Item).order_by(Item.id),
        session=session,
        page=1,
        per_page=2,
        count_query=select(literal(17)),
    )

    assert [item.id for item in result.items] == [1, 2]
    assert result.total == 17


@pytest.mark.integration
def test_paginate_select_preserves_multi_column_rows(session: Session) -> None:
    _seed(session)

    result = paginate(
        select(Item.id, Item.name).order_by(Item.id),
        session=session,
        page=1,
        per_page=2,
    )

    assert result.items == [(1, "item-1"), (2, "item-2")]


@pytest.mark.integration
@pytest.mark.parametrize("item_count,page,expected_total", [(5, 4, 5), (0, 1, 0)])
def test_paginate_select_handles_empty_pages(
    session: Session,
    item_count: int,
    page: int,
    expected_total: int,
) -> None:
    _seed(session, item_count)

    result = paginate(select(Item).order_by(Item.id), session=session, page=page, per_page=2)

    assert result.items == []
    assert result.total == expected_total


@pytest.mark.integration
def test_paginate_select_requires_session() -> None:
    with pytest.raises(TypeError, match="session is required when paginating a Select"):
        paginate(select(Item))


async def _seed_async(session: AsyncSession, count: int = 5) -> None:
    session.add_all(Item(id=index, name=f"item-{index}") for index in range(1, count + 1))
    await session.commit()


@pytest.fixture
async def async_session() -> AsyncSession:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    async with AsyncSession(engine) as database_session:
        yield database_session
    await engine.dispose()


@pytest.mark.integration
@pytest.mark.asyncio
async def test_async_paginate_select_returns_total_and_requested_offset(
    async_session: AsyncSession,
) -> None:
    await _seed_async(async_session)

    result = await pagination.async_paginate(
        select(Item).order_by(Item.id),
        session=async_session,
        page=2,
        per_page=2,
    )

    assert [item.id for item in result.items] == [3, 4]
    assert result.total == 5
    assert result.pages == 3


@pytest.mark.integration
@pytest.mark.asyncio
async def test_async_paginate_select_uses_custom_count_query(
    async_session: AsyncSession,
) -> None:
    await _seed_async(async_session)

    result = await pagination.async_paginate(
        select(Item).order_by(Item.id),
        session=async_session,
        page=1,
        per_page=2,
        count_query=select(literal(11)),
    )

    assert [item.id for item in result.items] == [1, 2]
    assert result.total == 11


@pytest.mark.integration
@pytest.mark.asyncio
async def test_async_paginate_select_preserves_multi_column_rows(
    async_session: AsyncSession,
) -> None:
    await _seed_async(async_session)

    result = await pagination.async_paginate(
        select(Item.id, Item.name).order_by(Item.id),
        session=async_session,
        page=1,
        per_page=2,
    )

    assert result.items == [(1, "item-1"), (2, "item-2")]


@pytest.mark.integration
@pytest.mark.asyncio
async def test_paginate_select_rejects_async_session(async_session: AsyncSession) -> None:
    with pytest.raises(TypeError, match="use async_paginate"):
        paginate(select(Item), session=async_session)


@pytest.mark.integration
@pytest.mark.asyncio
@pytest.mark.parametrize("item_count,page,expected_total", [(5, 4, 5), (0, 1, 0)])
async def test_async_paginate_select_handles_empty_pages(
    async_session: AsyncSession,
    item_count: int,
    page: int,
    expected_total: int,
) -> None:
    await _seed_async(async_session, item_count)

    result = await pagination.async_paginate(
        select(Item).order_by(Item.id),
        session=async_session,
        page=page,
        per_page=2,
    )

    assert result.items == []
    assert result.total == expected_total
