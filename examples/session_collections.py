"""Collection endpoints: many rows in one transaction, all or nothing.

``create_many`` calls ``User.post`` for each row. Both share one transaction, and only the root
call commits it. One refused row rolls back the whole collection.
"""

from __future__ import annotations

import asyncio

from stackemic import POST, BaseModel, Session, Stack, Stackemic
from stackemic.databases import SQLite
from stackemic.errors import ConflictError
from stackemic.schema import Integer, Mapped, String, mapped_column


class User(Stack(BaseModel)):
    """Create users one by one or together, and filter them by team."""

    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(
        String(255), nullable=False, unique=True, doc="Unique name of the user."
    )
    team: Mapped[str] = mapped_column(
        String(64), nullable=False, index=True, doc="Team of the user."
    )

    def post(self, name, team) -> User:
        """Create one user."""
        if Session.query(User).filter(User.name == name).first() is not None:
            raise ConflictError(f"user {name} already exists")
        row = User(name=name, team=team)
        Session.add(row)
        Session.commit()
        return row

    @POST
    def create_many(self, names: list[str], team) -> list[User]:
        """Create several users of one team. One refused name rolls back all of them.

        Args:
            names: Names of the new users, in creation order.
        """
        return [User.post(self, name=name, team=team) for name in names]

    def get(self, team: str | None = None) -> list[User]:
        """List users in creation order.

        Args:
            team: Keep only the users of this team. Omit to include every user.
        """
        query = Session.query(User).order_by(User.id)
        if team is not None:
            query = query.filter(User.team == team)
        return query.all()


api = Stackemic(
    "session-collections",
    stacks=[User],
    database=SQLite(),
    prefix="/api",
    mode="dev",
    # Local demonstration without user accounts.
    policy_defaults={"auth": {"enabled": False, "required": False}},
)
app = api.app


async def main() -> None:
    async with app.router.lifespan_context(app):
        users = api.astack(User)
        await users.post(name="Ada", team="research")
        await users.create_many(names=["Grace", "Edsger"], team="compilers")

        try:
            await users.create_many(names=["Barbara", "Ada"], team="compilers")
        except ConflictError as error:
            print("refused:", error)

        print("all:", [user.name for user in await users.get()])
        print("compilers:", [user.name for user in await users.get(team="compilers")])


if __name__ == "__main__":
    asyncio.run(main())
