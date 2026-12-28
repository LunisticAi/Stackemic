"""Two Constellations in one transaction: a release and its history event, or neither.

``Project`` is one class with two companions, ``Releases`` and ``History``. ``main`` shows how
to use it: publish two releases, publish one label again, then read ``projects.releases`` and
``projects.history``. The refused release leaves no history event, because the two companions
write in the transaction of ``publish``.
"""

from __future__ import annotations

import asyncio

from stackemic import GET, POST, BaseModel, Constellation, Session, Stack, Stackemic
from stackemic.databases import SQLite
from stackemic.errors import ConflictError, NotFoundError
from stackemic.schema import (
    ForeignKey,
    Integer,
    Mapped,
    String,
    Text,
    UniqueConstraint,
    mapped_column,
)


class Releases(Constellation):
    """The releases of one project."""

    __tablename__ = "project_releases"
    __constraints__ = [UniqueConstraint("project_id", "label", name="uq_project_releases_label")]

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey("projects.id"), nullable=False, index=True, doc="Project of this release."
    )
    label: Mapped[str] = mapped_column(String(32), nullable=False, doc="Release label.")
    notes: Mapped[str] = mapped_column(Text, nullable=False, doc="Release notes.")

    def add(self, project_id, label, notes) -> Releases:
        releases = Session.query(Releases).filter(Releases.project_id == project_id)
        if releases.filter(Releases.label == label).first() is not None:
            raise ConflictError(f"release {label} already exists")
        row = Releases(project_id=project_id, label=label, notes=notes)
        Session.add(row)
        Session.flush()
        return row

    @GET("for_project/{project_id}")
    def for_project(self, project_id) -> list[Releases]:
        """List the releases of one project, oldest first."""
        return (
            Session.query(Releases)
            .filter(Releases.project_id == project_id)
            .order_by(Releases.id)
            .all()
        )


class History(Constellation):
    """The events of one project."""

    __tablename__ = "project_history"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey("projects.id"), nullable=False, index=True, doc="Project of this event."
    )
    event: Mapped[str] = mapped_column(String(64), nullable=False, doc="What happened.")

    def record(self, project_id, event) -> History:
        row = History(project_id=project_id, event=event)
        Session.add(row)
        Session.flush()
        return row

    @GET("for_project/{project_id}")
    def for_project(self, project_id) -> list[History]:
        """List the events of one project, oldest first."""
        return (
            Session.query(History)
            .filter(History.project_id == project_id)
            .order_by(History.id)
            .all()
        )


class Project(Stack(BaseModel, Releases, History)):
    """Create projects and publish their releases."""

    __tablename__ = "projects"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False, doc="Name of the project.")
    current: Mapped[str | None] = mapped_column(
        String(32), nullable=True, doc="Label of the latest release. Empty before the first one."
    )

    def post(self, name) -> Project:
        """Create a project without a release."""
        row = Project(name=name)
        Session.add(row)
        Session.commit()
        return row

    @GET("{id}")
    def read(self, id) -> Project:
        """Return one project by id."""
        row = Session.get(Project, id)
        if row is None:
            raise NotFoundError(f"project {id} does not exist")
        return row

    @POST("{id}/publish")
    def publish(self, id, label: str, notes: str) -> Project:
        """Publish a release: the project, the release, and the event commit together.

        Args:
            label: New release label, unique in the project.
            notes: Text of the release notes.
        """
        project = Project.read(self, id)
        project.current = label
        History.record(self, project_id=id, event=f"published {label}")
        Releases.add(self, project_id=id, label=label, notes=notes)
        Session.commit()
        return project


api = Stackemic(
    "constellation-showcase",
    stacks=[Project],
    database=SQLite(),
    prefix="/api",
    mode="dev",
    # Local demonstration without user accounts.
    policy_defaults={"auth": {"enabled": False, "required": False}},
)
app = api.app


async def main() -> None:
    async with app.router.lifespan_context(app):
        projects = api.astack(Project)

        # Publish two releases. Each call writes the project, a release, and an event.
        project = await projects.post(name="Handbook")
        await projects.publish(id=project.id, label="1.0", notes="First release")
        await projects.publish(id=project.id, label="1.1", notes="Second release")

        # Publish a label again. The error also removes the event that was already written.
        try:
            await projects.publish(id=project.id, label="1.0", notes="Again")
        except ConflictError as error:
            print("refused:", error)

        # Read the project, then each companion: projects.<companion>.<method>.
        current = await projects.read(id=project.id)
        releases = await projects.releases.for_project(project_id=project.id)
        events = await projects.history.for_project(project_id=project.id)
        print("current release:", current.current)
        print("releases:", [release.label for release in releases])
        print("history:", [event.event for event in events])


if __name__ == "__main__":
    asyncio.run(main())
