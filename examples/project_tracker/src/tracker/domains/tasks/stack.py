"""The tasks domain: tasks, their projects, their comments, and the board workflow."""

from __future__ import annotations

from stackemic import GET, POST, BaseModel, Constellation, Session, Stack
from stackemic.errors import NotFoundError, ValidationError
from stackemic.schema import (
    Boolean,
    ForeignKey,
    Integer,
    Mapped,
    String,
    Text,
    mapped_column,
)


class Task(BaseModel):
    """Create, list, and complete tasks."""

    __tablename__ = "tasks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    title: Mapped[str] = mapped_column(
        String(200), nullable=False, doc="Short task summary shown on the board."
    )
    done: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, doc="True once the task is completed."
    )
    project_id: Mapped[int] = mapped_column(
        ForeignKey("projects.id"),
        nullable=False,
        index=True,
        doc="Identifier of the project that owns the task.",
    )

    def post(self, project_id, title) -> Task:
        """Create a task under a project and return the stored row."""
        if not title.strip():
            raise ValidationError("title cannot be empty", details={"field": "title"})
        if Session.get(Project, project_id) is None:
            raise NotFoundError(f"project {project_id} does not exist")
        row = Task(project_id=project_id, title=title)
        Session.add(row)
        Session.commit()
        return row

    def get(self, done: bool | None = None) -> list[Task]:
        """List tasks ordered by id, optionally filtered by completion state.

        Args:
            done: Keep only tasks in this completion state.
                Omit to include every task.
        """
        query = Session.query(Task).order_by(Task.id)
        if done is not None:
            query = query.filter(Task.done == done)
        return query.all()

    @GET("{id}")
    def read(self, id) -> Task:
        """Return one task by id."""
        row = Session.get(Task, id)
        if row is None:
            raise NotFoundError(f"task {id} does not exist")
        return row

    @POST
    def complete(self, id) -> Task:
        """Mark one task as done and return the updated row."""
        row = Task.read(self, id)
        row.done = True
        Session.commit()
        return row

    @GET
    def summary(self) -> dict[str, object]:
        """Summarize task completion through the reporting formatter."""
        return self.ctx.orbits.reporting.formatter.summary(Task.get(self))


class Project(BaseModel):
    """The project that owns tasks. The board workflow creates it."""

    __tablename__ = "projects"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(
        String(120), nullable=False, unique=True, doc="Unique project name."
    )


class Comment(Constellation):
    """Comments attached to one task."""

    __tablename__ = "{primary_table}_comments"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    task_id: Mapped[int] = mapped_column(
        ForeignKey("tasks.id"),
        nullable=False,
        index=True,
        doc="Identifier of the commented task.",
    )
    author: Mapped[str] = mapped_column(
        String(120), nullable=False, doc="Display name of the comment author."
    )
    body: Mapped[str] = mapped_column(Text, nullable=False, doc="Comment text.")

    @POST
    def add(self, task_id, author, body) -> Comment:
        """Attach a comment to a task."""
        Task.read(self, task_id)
        row = Comment(task_id=task_id, author=author, body=body)
        Session.add(row)
        Session.commit()
        return row

    @GET("for_task/{task_id}")
    def for_task(self, task_id) -> list[Comment]:
        """List one task's comments in posting order."""
        return Session.query(Comment).filter(Comment.task_id == task_id).order_by(Comment.id).all()


class Tracker(Stack(Task, Project, Comment)):
    """Coordinate tracker projects and tasks.

    Owns the workflows that span the tracker models.
    """

    __route__ = "board"

    @POST("with_project")
    def create_with_project(self, project_name: str, title) -> dict[str, object]:
        """Create a project and its first task in one transaction.

        Args:
            project_name: Name of the project to create or reuse.
        """
        project = Session.query(Project).filter(Project.name == project_name).first()
        if project is None:
            project = Project(name=project_name)
            Session.add(project)
            Session.flush()
        task = Task.post(self, project.id, title)
        Session.commit()
        return {"project": project.name, "task": task}
