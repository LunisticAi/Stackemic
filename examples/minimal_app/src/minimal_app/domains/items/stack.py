"""The items domain: one table and its endpoints."""

from __future__ import annotations

from stackemic import GET, POST, BaseModel, Session, Stack
from stackemic.schema import Integer, Mapped, String, mapped_column


class Item(Stack(BaseModel)):
    """Create and list items.

    Every route is closed by default. ``auth=False`` opens these two, because this local
    example has no user accounts.
    """

    __tablename__ = "items"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(
        String(120), nullable=False, doc="Name shown in the item list."
    )

    @POST(auth=False)
    def post(self, name) -> Item:
        """Create one item."""
        row = Item(name=name)
        Session.add(row)
        Session.commit()
        return row

    @GET(auth=False)
    def get(self) -> list[Item]:
        """List every item in creation order."""
        return Session.query(Item).order_by(Item.id).all()
