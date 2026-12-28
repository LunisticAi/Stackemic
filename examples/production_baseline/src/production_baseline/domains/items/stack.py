"""The items domain of the production baseline."""

from __future__ import annotations

from stackemic import DELETE, BaseModel, Session, Stack
from stackemic.errors import NotFoundError
from stackemic.schema import Integer, Mapped, String, mapped_column


class Item(Stack(BaseModel)):
    """Create, list, and remove items."""

    __tablename__ = "items"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(
        String(120), nullable=False, index=True, doc="Name of the item."
    )

    def post(self, name) -> Item:
        """Create one item."""
        row = Item(name=name)
        Session.add(row)
        Session.commit()
        return row

    def get(self) -> list[Item]:
        """List every item in creation order."""
        return Session.query(Item).order_by(Item.id).all()

    @DELETE("{id}")
    def remove(self, id) -> dict[str, int]:
        """Remove one item and return its id."""
        row = Session.get(Item, id)
        if row is None:
            raise NotFoundError(f"item {id} does not exist")
        Session.delete(row)
        Session.commit()
        return {"id": id}
