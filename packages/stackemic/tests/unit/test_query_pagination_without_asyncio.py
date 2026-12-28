"""Synchronous pagination must not depend on the SQLAlchemy asyncio extension.

SQLAlchemy 2.1 raises ImportError for ``sqlalchemy.ext.asyncio`` when greenlet is
absent, and greenlet is only part of the ``sqlalchemy[asyncio]`` extra. Each test
runs in a fresh interpreter so the blocked import cannot leak into other tests.
"""

from __future__ import annotations

import subprocess
import sys
import textwrap

import pytest

_BLOCK_ASYNCIO = """
import importlib.abc
import sys


class _BlockAsyncio(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname == "sqlalchemy.ext.asyncio" or fullname.startswith(
            "sqlalchemy.ext.asyncio."
        ):
            raise ImportError(
                "the greenlet library is required to use this function",
                name=fullname,
            )
        return None


sys.meta_path.insert(0, _BlockAsyncio())
"""


def _run(body: str) -> subprocess.CompletedProcess[str]:
    script = _BLOCK_ASYNCIO + textwrap.dedent(body)
    return subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


def test_sync_pagination_works_when_sqlalchemy_asyncio_is_unimportable() -> None:
    completed = _run(
        """
        from sqlalchemy import Integer, String, create_engine, select
        from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column

        from stackemic.query import pagination
        from stackemic.query.pagination import cursor_paginate, paginate

        assert pagination.SQLALCHEMY_AVAILABLE is True


        class Base(DeclarativeBase):
            pass


        class Item(Base):
            __tablename__ = "items"
            id: Mapped[int] = mapped_column(Integer, primary_key=True)
            name: Mapped[str] = mapped_column(String)


        engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(engine)
        with Session(engine) as session:
            session.add_all(Item(id=index, name=f"item-{index}") for index in range(1, 6))
            session.commit()

            page = paginate(select(Item).order_by(Item.id), session=session, page=2, per_page=2)
            assert [item.id for item in page.items] == [3, 4], page.items
            assert page.total == 5

            first = cursor_paginate(session.query(Item), limit=2)
            assert [item.id for item in first.items] == [1, 2], first.items
            second = cursor_paginate(session.query(Item), cursor=first.next_cursor, limit=2)
            assert [item.id for item in second.items] == [3, 4], second.items
        print("ok")
        """
    )

    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.strip().endswith("ok")


def test_missing_sqlalchemy_names_the_missing_module() -> None:
    completed = _run(
        """
        import importlib.abc
        import sys


        class _BlockSqlalchemy(importlib.abc.MetaPathFinder):
            def find_spec(self, fullname, path=None, target=None):
                if fullname == "sqlalchemy" or fullname.startswith("sqlalchemy."):
                    raise ImportError(f"No module named {fullname!r}", name=fullname)
                return None


        for name in [name for name in sys.modules if name.startswith("sqlalchemy")]:
            del sys.modules[name]
        sys.meta_path.insert(0, _BlockSqlalchemy())

        from stackemic.query import pagination

        assert pagination.SQLALCHEMY_AVAILABLE is False
        try:
            pagination.cursor_paginate(object(), limit=1)
        except ImportError as exc:
            print(str(exc))
        else:
            raise AssertionError("cursor_paginate did not raise ImportError")
        """
    )

    assert completed.returncode == 0, completed.stderr
    message = completed.stdout.strip()
    assert "SQLAlchemy is required for query pagination" in message
    assert "missing module: sqlalchemy" in message


@pytest.mark.parametrize("limit", [0, -1, 1001, True, 2.0, "5"])
def test_cursor_paginate_refuses_a_limit_out_of_range(limit) -> None:
    from stackemic.query.pagination import cursor_paginate

    with pytest.raises(ValueError, match="limit must be between 1 and 1000"):
        cursor_paginate([1, 2, 3], limit=limit)  # type: ignore[arg-type]

    assert cursor_paginate(list(range(5)), limit=1000).items == [0, 1, 2, 3, 4]
