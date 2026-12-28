"""Use a model that keeps its versions: write, edit, read the history, and restore.

``Article`` is one class with two tables: its own, and the ``Versions`` companion.
``main`` shows how to use it:

- ``articles.post(...)`` and ``articles.revise(...)`` save a version with each change.
- ``articles.versions.history(...)`` reads the companion from Python.
- ``GET /api/article_versions/history/1`` reads it over HTTP.
- ``articles.restore(...)`` goes back to an earlier version.
"""

from __future__ import annotations

import asyncio

import httpx
from stackemic import GET, PATCH, POST, BaseModel, Constellation, Session, Stack, Stackemic
from stackemic.databases import SQLite
from stackemic.errors import NotFoundError
from stackemic.schema import (
    ForeignKey,
    Integer,
    Mapped,
    String,
    Text,
    UniqueConstraint,
    mapped_column,
)


class Versions(Constellation):
    """Every text that an article had."""

    __tablename__ = "article_versions"
    __constraints__ = [UniqueConstraint("article_id", "number", name="uq_article_versions_number")]

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    article_id: Mapped[int] = mapped_column(
        ForeignKey("articles.id"), nullable=False, index=True, doc="Article of this version."
    )
    number: Mapped[int] = mapped_column(Integer, nullable=False, doc="Version number, from 1.")
    body: Mapped[str] = mapped_column(Text, nullable=False, doc="Text of this version.")

    # `append` and `at` have no decorator: only the article endpoints call them.
    def append(self, article_id, body) -> Versions:
        number = Session.query(Versions).filter(Versions.article_id == article_id).count() + 1
        row = Versions(article_id=article_id, number=number, body=body)
        Session.add(row)
        Session.flush()
        return row

    def at(self, article_id, number) -> Versions:
        row = (
            Session.query(Versions)
            .filter(Versions.article_id == article_id, Versions.number == number)
            .first()
        )
        if row is None:
            raise NotFoundError(f"article {article_id} has no version {number}")
        return row

    @GET("history/{article_id}")
    def history(self, article_id) -> list[Versions]:
        """List the versions of one article, oldest first."""
        return (
            Session.query(Versions)
            .filter(Versions.article_id == article_id)
            .order_by(Versions.number)
            .all()
        )


class Article(Stack(BaseModel, Versions)):
    """Write articles, and go back to an earlier text."""

    __tablename__ = "articles"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    title: Mapped[str] = mapped_column(String(255), nullable=False, doc="Title of the article.")
    body: Mapped[str] = mapped_column(Text, nullable=False, doc="Current text of the article.")

    def post(self, title, body) -> Article:
        """Create an article and its first version in one transaction."""
        row = Article(title=title, body=body)
        Session.add(row)
        Session.flush()
        Versions.append(self, article_id=row.id, body=body)
        Session.commit()
        return row

    @PATCH("{id}")
    def revise(self, id, body) -> Article:
        """Replace the text of an article and record the new version."""
        row = Session.get(Article, id)
        if row is None:
            raise NotFoundError(f"article {id} does not exist")
        row.body = body
        Versions.append(self, article_id=id, body=body)
        Session.commit()
        return row

    @POST("{id}/restore")
    def restore(self, id, number: int) -> Article:
        """Give an article the text of an earlier version. The history keeps every version.

        Args:
            number: Version to restore.
        """
        version = Versions.at(self, article_id=id, number=number)
        return Article.revise(self, id=id, body=version.body)


api = Stackemic(
    "constellation-direct-access",
    stacks=[Article],
    database=SQLite(),
    prefix="/api",
    mode="dev",
    # Local demonstration without user accounts.
    policy_defaults={"auth": {"enabled": False, "required": False}},
)
app = api.app


async def main() -> None:
    async with app.router.lifespan_context(app):
        articles = api.astack(Article)

        # Write an article, then change it. Each call saves a version.
        article = await articles.post(title="Stackemic", body="First text")
        await articles.revise(id=article.id, body="Second text")

        # Read the companion from Python: articles.versions.<method>.
        for version in await articles.versions.history(article_id=article.id):
            print(f"version {version.number}: {version.body}")

        # Go back to version 1. The restore is a new version.
        restored = await articles.restore(id=article.id, number=1)
        print("restored text:", restored.body)

        # A version that does not exist changes nothing.
        try:
            await articles.restore(id=article.id, number=9)
        except NotFoundError as error:
            print("refused:", error)

        # Use the same application over HTTP.
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://example"
        ) as client:
            edited = await client.patch(f"/api/articles/{article.id}", json={"body": "Third text"})
            edited.raise_for_status()
            history = await client.get(f"/api/article_versions/history/{article.id}")
            history.raise_for_status()
            print("history over HTTP:", [version["body"] for version in history.json()])


if __name__ == "__main__":
    asyncio.run(main())
