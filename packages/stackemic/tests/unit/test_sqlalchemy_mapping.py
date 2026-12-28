from __future__ import annotations

from typing import Optional

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from stackemic import BaseModel, Session


def test_basemodel_is_sqlalchemy_mapped():
    class Widget(BaseModel):
        __tablename__ = "sqlalchemy_widget"
        id: int
        name: str
        note: Optional[str]

    assert hasattr(Widget, "__mapper__")
    assert hasattr(Widget, "__table__")


def test_session_query_basemodel():
    class Item(BaseModel):
        __tablename__ = "sqlalchemy_item"
        id: int
        name: str

    engine = create_engine("sqlite://")
    Item.__table__.metadata.create_all(engine)
    SessionLocal = sessionmaker(bind=engine)

    with SessionLocal() as db:
        with Session.use(db):
            Session.add(Item(id=1, name="alpha"))
            Session.commit()
            rows = Session.query(Item).all()

    assert len(rows) == 1
    assert rows[0].name == "alpha"
