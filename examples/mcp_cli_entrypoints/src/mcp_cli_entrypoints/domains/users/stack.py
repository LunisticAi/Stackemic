"""The users domain shared by the CLI and the MCP server."""

from __future__ import annotations

from stackemic import GET, POST, BaseModel, Session, Stack
from stackemic.errors import NotFoundError
from stackemic.schema import Integer, Mapped, String, mapped_column


class User(Stack(BaseModel)):
    """Register users and look them up by name."""

    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(
        String(120), nullable=False, unique=True, doc="Unique name of the user."
    )

    @POST
    def register(self, name) -> User:
        """Register a user, or return the user that already has this name."""
        row = Session.query(User).filter(User.name == name).first()
        if row is None:
            row = User(name=name)
            Session.add(row)
            Session.commit()
        return row

    @GET
    def identity(self, name) -> User:
        """Return the registered user with this name."""
        row = Session.query(User).filter(User.name == name).first()
        if row is None:
            raise NotFoundError(f"no user is named {name}")
        return row
