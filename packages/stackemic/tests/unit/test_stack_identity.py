from __future__ import annotations

from stackemic import GET, BaseModel, Stack
from stackemic.core.stacks.identity import model_identifier, stack_identity


class IdentityProject(BaseModel):
    __tablename__ = "stack_identity_projects"

    title: str


class IdentityRevision(BaseModel):
    __tablename__ = "stack_identity_revisions"

    number: int


def test_authored_hybrid_stack_keeps_its_own_identity_and_primary_model() -> None:
    class Projects(Stack(IdentityProject, IdentityRevision)):
        pass

    assert stack_identity(Projects) == (model_identifier(Projects), "Projects", IdentityProject)


def test_stacks_with_the_same_primary_model_keep_distinct_identities() -> None:
    class Projects(Stack(IdentityProject)):
        pass

    class ProjectAdmin(Stack(IdentityProject)):
        pass

    assert stack_identity(Projects).stack_id != stack_identity(ProjectAdmin).stack_id
    assert stack_identity(Projects).primary is stack_identity(ProjectAdmin).primary


def test_anonymous_stack_takes_the_identity_of_its_model() -> None:
    anonymous = Stack(IdentityProject)

    assert stack_identity(anonymous) == (
        model_identifier(IdentityProject),
        "IdentityProject",
        IdentityProject,
    )


def test_single_base_stack_table_is_its_own_primary_model() -> None:
    class Tasks(Stack(BaseModel)):
        __tablename__ = "stack_identity_tasks"

        title: str

    assert stack_identity(Tasks) == (model_identifier(Tasks), "Tasks", Tasks)


def test_route_only_stack_surface_is_its_own_primary_model() -> None:
    class Health(Stack(BaseModel)):
        @GET("ping")
        def ping(self) -> str:
            return "pong"

    assert stack_identity(Health) == (model_identifier(Health), "Health", Health)


def test_anonymous_route_only_stack_takes_the_identity_of_its_model() -> None:
    class IdentityHealth(BaseModel):
        @GET("ping")
        def ping(self) -> str:
            return "pong"

    assert stack_identity(Stack(IdentityHealth)) == (
        model_identifier(IdentityHealth),
        "IdentityHealth",
        IdentityHealth,
    )
