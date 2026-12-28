"""Quickstart: define one stack, start the application, and call it over HTTP."""

from __future__ import annotations

import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx
from stackemic import BaseModel, Session, Stack, Stackemic
from stackemic.databases import SQLite
from stackemic.schema import Integer, Mapped, String, mapped_column


class User(Stack(BaseModel)):
    """Create and list users."""

    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False, doc="Full name of the user.")
    email: Mapped[str] = mapped_column(
        String(255), nullable=False, unique=True, doc="Unique address of the user."
    )

    def post(self, name, email) -> User:
        """Create one user."""
        row = User(name=name, email=email)
        Session.add(row)
        Session.commit()
        return row

    def get(self, email: str | None = None) -> list[User]:
        """List users in creation order.

        Args:
            email: Keep only the user with this address. Omit to include every user.
        """
        query = Session.query(User).order_by(User.id)
        if email is not None:
            query = query.filter(User.email == email)
        return query.all()


def build_api(root: Path) -> Stackemic:
    return Stackemic(
        "quickstart",
        stacks=[User],
        database=SQLite(root / "quickstart.db"),
        project_root=root,
        prefix="/api",
        mode="dev",
        # Local demonstration without user accounts.
        policy_defaults={"auth": {"enabled": False, "required": False}},
    )


async def main() -> None:
    with TemporaryDirectory(prefix="stackemic-quickstart-") as directory:
        api = build_api(Path(directory))
        print("routes:", [(route.http_method, route.path) for route in api.config.routes])

        async with (
            api.app.router.lifespan_context(api.app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=api.app), base_url="http://quickstart"
            ) as client,
        ):
            for name, email in (("Ada", "ada@example.com"), ("Grace", "grace@example.com")):
                created = await client.post("/api/users", json={"name": name, "email": email})
                created.raise_for_status()
                print("created:", created.json()["id"], created.json()["name"])

            everyone = await client.get("/api/users")
            everyone.raise_for_status()
            print("all users:", [user["name"] for user in everyone.json()])

            grace = await client.get("/api/users", params={"email": "grace@example.com"})
            grace.raise_for_status()
            print("filtered:", [user["name"] for user in grace.json()])


if __name__ == "__main__":
    asyncio.run(main())
