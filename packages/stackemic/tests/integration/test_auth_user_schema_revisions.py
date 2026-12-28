"""A BaseUser table that an application revision created without the token version column.

BaseUser maps `token_version`. The application owns the table of its user model, so its own
revisions must create that column. A development start warns when its revisions lack it, and
the revision that adds it keeps the users that exist.
"""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from stackemic import GET, SchemaManagementConfig, Stack, Stackemic
from stackemic.adapters.starlette import StarletteAdapter
from stackemic.databases import SQLite
from stackemic.databases.migrations import (
    create_revision,
    database_engine,
    migration_connection,
    upgrade_database,
)
from stackemic.plugins.auth import Auth, AuthConfig, BaseUser
from stackemic.plugins.auth.providers import JWTConfig, JWTProvider
from stackemic.runtime.boot.schema_startup import initialize_managed_schema_if_needed
from stackemic.runtime.services.schema_management.target import migration_target
from stackemic.tooling.migrations.upgrade import upgrade_application_database
from stackemic.tooling.testing.helpers import LifespanTestClient

pytestmark = [pytest.mark.integration, pytest.mark.migration_lifecycle]

_SECRET = "revision-user-secret-" * 3


class RevisionUser(BaseUser):
    __tablename__ = "revision_users"


class RevisionUserStack(Stack(RevisionUser)):
    @GET("me")
    def me(self) -> dict[str, str]:
        return {"email": self.current_user.email}


def _app(project: Path, *, schema: str) -> Stackemic:
    return Stackemic(
        "revision-user-auth",
        stacks=[RevisionUserStack],
        database=SQLite(str(project / "app.db")),
        prefix="/api",
        plugins=[
            Auth(config=AuthConfig(jwt=JWTConfig(secret_key=_SECRET), user_model=RevisionUser))
        ],
        adapters=[StarletteAdapter()],
        mode="dev" if schema == "bootstrap" else "prod",
        schema_management=SchemaManagementConfig(mode=schema),
        project_root=project,
    )


def _revision_without_token_version(app: Stackemic) -> None:
    """Write the first revision of the user table as a release before token_version wrote it."""

    path = create_revision(migration_target(app), app=app, message="users")
    lines = path.read_text(encoding="utf-8").splitlines()
    kept = [line for line in lines if "token_version" not in line]
    assert len(kept) == len(lines) - 1
    path.write_text("\n".join(kept) + "\n", encoding="utf-8")


def test_startup_warns_when_a_user_table_lacks_the_token_version_column(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    app = _app(tmp_path, schema="bootstrap")
    try:
        _revision_without_token_version(app)
        with caplog.at_level("WARNING", logger="stackemic.schema"):
            initialize_managed_schema_if_needed(app)
    finally:
        app.database_runtime.engine.dispose()

    assert 'alembic revision --autogenerate -m "<change>"' in caplog.text


def test_the_token_version_revision_keeps_existing_users_signed_in(tmp_path: Path) -> None:
    app = _app(tmp_path, schema="verify")
    try:
        _revision_without_token_version(app)
        target = migration_target(app)
        assert target.database is not None
        engine = database_engine(target.database)
        try:
            # The database of an earlier release: its revision has no token_version column.
            with migration_connection(engine) as connection:
                upgrade_database(target, connection, app=app)
        finally:
            engine.dispose()
        with closing(sqlite3.connect(target.database)) as connection, connection:
            connection.execute(
                "INSERT INTO revision_users "
                "(id, created_at, updated_at, email, hashed_password, is_active, is_superuser) "
                "VALUES (1, '2026-01-01 00:00:00', '2026-01-01 00:00:00', "
                "'owner@example.test', 'unused', 1, 0)"
            )

        create_revision(target, app=app, message="token version")
        upgrade_application_database(app)
        token = JWTProvider(JWTConfig(secret_key=_SECRET)).create_access_token(
            {"sub": "1"}, token_version=0
        )
        with LifespanTestClient(app.app, raise_server_exceptions=False) as client:
            response = client.get(
                "/api/revision_users/me", headers={"Authorization": f"Bearer {token}"}
            )
    finally:
        app.database_runtime.engine.dispose()

    assert response.status_code == 200, response.text
    assert response.json() == {"email": "owner@example.test"}
    with closing(sqlite3.connect(target.database)) as connection:
        assert connection.execute("SELECT token_version FROM revision_users").fetchall() == [(0,)]
