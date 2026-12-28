"""A request with a JWT tenant cannot enqueue an application durable job."""

from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy import Boolean, Integer, String, text
from sqlalchemy.orm import Mapped, mapped_column
from stackemic import POST, BaseModel, SchemaManagementConfig, Session, Stack, Stackemic
from stackemic.core.models.decorators import job
from stackemic.databases import SQLite
from stackemic.plugins.auth import Auth, AuthConfig
from stackemic.plugins.auth.providers import JWTConfig, JWTProvider
from stackemic.runtime.jobs.schema import JOBS_TABLE
from stackemic.tooling.testing.helpers import LifespanTestClient as TestClient

_JWT = JWTConfig(secret_key="local-only-secret-local-only-secret-1234")


class TenantJobUser(BaseModel):
    __tablename__ = "tenant_job_users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    token_version: Mapped[int] = mapped_column(Integer, default=0)


class TenantOrder(Stack(BaseModel)):
    __tablename__ = "tenant_job_orders"
    __tenant_key__ = "tenant_id"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[str] = mapped_column(String(40))

    @job
    async def confirm(self, label: str) -> None:
        async with self.job.finish("succeeded", "confirmed", {"label": label}):
            pass

    @POST("place")
    def place(self) -> dict:
        Session.add(TenantOrder())
        self.jobs.enqueue(TenantOrder.confirm, {"label": "placed"}, idempotency_key="place")
        return {}

    @POST("place_framework")
    def place_framework(self) -> dict:
        Session.add(TenantOrder())
        self.jobs.enqueue_framework(
            TenantOrder.confirm, {"label": "placed"}, idempotency_key="place"
        )
        return {}


def _app(tmp_path: Path) -> Stackemic:
    return Stackemic(
        "tenant-jobs",
        stacks=[TenantOrder, Stack(TenantJobUser)],
        database=SQLite(str(tmp_path / "tenant-jobs.db")),
        project_root=tmp_path,
        mode="dev",
        schema_management=SchemaManagementConfig(mode="bootstrap"),
        policy_defaults={"auth": {"enabled": True, "required": True}},
        plugins=[Auth(AuthConfig(jwt=_JWT, user_model=TenantJobUser, tenant_claim="tenant"))],
        jobs={},
    )


@pytest.mark.integration
@pytest.mark.parametrize(
    ("method_name", "message"),
    [
        ("place", "inside a trusted tenant scope"),
        ("place_framework", "accepts only a Stackemic framework job"),
    ],
)
def test_a_tenant_request_cannot_enqueue_an_application_job(
    tmp_path: Path, method_name: str, message: str
) -> None:
    # A durable job runs without a tenant, so a tenant request must not start one; only a
    # framework job, such as the embedded-index sync, passes enqueue_framework().
    app = _app(tmp_path)
    path = next(route.path for route in app.config.routes if route.method_name == method_name)
    token = JWTProvider(_JWT).create_access_token({"sub": "1", "tenant": "t1"}, token_version=0)

    with TestClient(app.app, raise_server_exceptions=False) as client:
        with app.database_runtime.session_local() as session:
            session.execute(
                text(
                    "insert into tenant_job_users (id, is_active, token_version, created_at, "
                    "updated_at) values (1, 1, 0, '2026-01-01 00:00:00', '2026-01-01 00:00:00')"
                )
            )
            session.commit()

        response = client.post(path, json={}, headers={"Authorization": f"Bearer {token}"})

        with app.database_runtime.session_local() as session:
            orders = session.execute(text("select count(*) from tenant_job_orders")).scalar_one()
            jobs = session.execute(text(f"select count(*) from {JOBS_TABLE.name}")).scalar_one()

    assert response.status_code >= 400
    assert message in response.text
    assert (orders, jobs) == (0, 0)
