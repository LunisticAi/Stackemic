"""Auth with a database user model on routes that run request admission first.

Routes with ``idempotency=True`` or ``autostart=...`` authorize the caller before
the execution scope opens its database session. The Auth plugin still loads the
user row, checks it, and hands the same principal to the endpoint.
"""

from __future__ import annotations

import sqlite3
import threading
from contextlib import closing
from typing import Any

import pydantic
import pytest
from stackemic import GET, POST, BaseModel, SchemaManagementConfig, Session, Stack, Stackemic
from stackemic.access import Access
from stackemic.adapters.starlette import StarletteAdapter
from stackemic.databases import SQLite
from stackemic.plugins.auth import Auth, AuthConfig
from stackemic.plugins.auth.providers import JWTConfig, JWTProvider
from stackemic.plugins.idempotency import Idempotency
from stackemic.tooling.testing.helpers import LifespanTestClient

pytestmark = pytest.mark.integration

_SECRET = "admission-secret-" * 3


class AdmissionUser(BaseModel):
    __tablename__ = "admission_users"

    email: str
    is_active: bool = True
    token_version: int = 0
    grants: str = ""
    charges: int = 0

    @property
    def granted(self) -> tuple[str, ...]:
        return tuple(self.grants.split(","))


class ChargeView(pydantic.BaseModel):
    id: str
    amount: int
    email: str


class _Service:
    def __init__(self) -> None:
        self.start_calls = 0
        self.stop_calls = 0

    async def start(self) -> None:
        self.start_calls += 1

    async def stop(self) -> None:
        self.stop_calls += 1


def _token(subject: str) -> str:
    return JWTProvider(JWTConfig(secret_key=_SECRET)).create_access_token(
        {"sub": str(subject)}, token_version=0
    )


def _headers(subject: str | None, key: str | None = None) -> dict[str, str]:
    headers: dict[str, str] = {}
    if subject is not None:
        headers["Authorization"] = f"Bearer {_token(subject)}"
    if key is not None:
        headers["Idempotency-Key"] = key
    return headers


def _app(
    tmp_path: Any,
    *,
    route_options: dict[str, Any],
    ctx: dict[str, Any] | None = None,
    calls: list[int] | None = None,
    gate: threading.Event | None = None,
) -> tuple[Stackemic, type]:
    handled = calls if calls is not None else []

    class Charge(Stack(BaseModel)):
        __tablename__ = "admission_charges"

        amount: int

        @POST("", permissions=["charges:write"], **route_options)
        def create(self, amount: int) -> dict[str, Any]:
            if gate is not None:
                gate.wait(timeout=10)
            user = self.current_user
            user.charges += 1
            handled.append(amount)
            charge = Charge(amount=amount)
            Session.add(charge)
            Session.flush()
            return {"id": charge.id, "amount": amount, "email": user.email}

        @POST("typed", permissions=["charges:write"], **route_options)
        def create_typed(self, amount: int) -> ChargeView:
            user = self.current_user
            handled.append(amount)
            charge = Charge(amount=amount)
            Session.add(charge)
            Session.flush()
            return ChargeView(id=str(charge.id), amount=amount, email=user.email)

    class Account(Stack(AdmissionUser)):
        @POST("seed", auth={"enabled": False})
        def seed(self, email: str, is_active: bool, grants: str) -> dict[str, str]:
            user = AdmissionUser(email=email, is_active=is_active, grants=grants, charges=0)
            Session.add(user)
            Session.flush()
            return {"id": user.id}

        @GET("me")
        def me(self) -> dict[str, Any]:
            user = Session.get(AdmissionUser, self.current_user.id)
            return {"email": user.email, "charges": user.charges}

    plugins: list[Any] = [
        Auth(config=AuthConfig(jwt=JWTConfig(secret_key=_SECRET), user_model=AdmissionUser))
    ]
    if route_options.get("idempotency"):
        plugins.insert(0, Idempotency())
    app = Stackemic(
        "admission-auth",
        stacks=[Charge, Account],
        access=Access(permissions=("charges:write",)),
        database=SQLite(str(tmp_path / "admission.db")),
        prefix="/api",
        plugins=plugins,
        adapters=[StarletteAdapter()],
        mode="dev",
        schema_management=SchemaManagementConfig(mode="bootstrap"),
        ctx=ctx,
        project_root=tmp_path,
    )
    return app, Charge


def _seed(client: LifespanTestClient, **users: dict[str, Any]) -> dict[str, str]:
    ids: dict[str, str] = {}
    for name, values in users.items():
        payload = {"email": f"{name}@example.test", "is_active": True, "grants": "", **values}
        response = client.post("/api/admission_users/seed", json=payload)
        assert response.status_code == 201, response.text
        ids[name] = response.json()["id"]
    return ids


def _idempotency_records(tmp_path: Any) -> int:
    with closing(sqlite3.connect(tmp_path / "admission.db")) as connection, connection:
        row = connection.execute("SELECT count(*) FROM stackemic_request_idempotency").fetchone()
    return int(row[0])


_WRITER = {"grants": "charges:write"}
_MISSING_USER = "00000000-0000-0000-0000-000000000000"


def test_idempotent_route_authorizes_database_user_and_replays(tmp_path) -> None:
    calls: list[int] = []
    app, _charge = _app(tmp_path, route_options={"idempotency": True}, calls=calls)

    with LifespanTestClient(app.app, raise_server_exceptions=False) as client:
        ids = _seed(client, writer=_WRITER)
        first = client.post(
            "/api/admission_charges", json={"amount": 5}, headers=_headers(ids["writer"], "k1")
        )
        replay = client.post(
            "/api/admission_charges", json={"amount": 5}, headers=_headers(ids["writer"], "k1")
        )
        conflict = client.post(
            "/api/admission_charges", json={"amount": 6}, headers=_headers(ids["writer"], "k1")
        )
        me = client.get("/api/admission_users/me", headers=_headers(ids["writer"]))

    assert first.status_code == 201, first.text
    assert first.json()["email"] == "writer@example.test"
    assert replay.status_code == 201
    assert replay.json() == first.json()
    assert replay.headers.get("idempotency-replayed") == "true"
    assert conflict.status_code == 409
    assert calls == [5]
    # The endpoint changed the admitted principal; the change belongs to the request session.
    assert me.json() == {"email": "writer@example.test", "charges": 1}


def test_principal_scoped_typed_return_authorizes_database_user_and_replays(tmp_path) -> None:
    calls: list[int] = []
    app, _charge = _app(
        tmp_path, route_options={"idempotency": {"scope": "principal"}}, calls=calls
    )

    with LifespanTestClient(app.app, raise_server_exceptions=False) as client:
        ids = _seed(client, writer=_WRITER, other=_WRITER)
        first = client.post(
            "/api/admission_charges/typed",
            json={"amount": 5},
            headers=_headers(ids["writer"], "typed"),
        )
        replay = client.post(
            "/api/admission_charges/typed",
            json={"amount": 5},
            headers=_headers(ids["writer"], "typed"),
        )
        other = client.post(
            "/api/admission_charges/typed",
            json={"amount": 5},
            headers=_headers(ids["other"], "typed"),
        )

    assert first.status_code == 201, first.text
    assert first.json()["email"] == "writer@example.test"
    assert replay.status_code == 201, replay.text
    assert replay.json() == first.json()
    assert replay.headers.get("idempotency-replayed") == "true"
    # The same key belongs to another principal, so it is a separate request.
    assert other.status_code == 201, other.text
    assert other.json()["email"] == "other@example.test"
    assert "idempotency-replayed" not in other.headers
    assert calls == [5, 5]


@pytest.mark.parametrize("user_state", ["missing", "inactive"])
def test_idempotent_route_refuses_unknown_or_inactive_user_without_record(
    tmp_path, user_state
) -> None:
    calls: list[int] = []
    app, _charge = _app(tmp_path, route_options={"idempotency": True}, calls=calls)

    with LifespanTestClient(app.app, raise_server_exceptions=False) as client:
        ids = _seed(client, inactive={**_WRITER, "is_active": False})
        subject = ids["inactive"] if user_state == "inactive" else _MISSING_USER
        response = client.post(
            "/api/admission_charges", json={"amount": 5}, headers=_headers(subject, "k1")
        )

        assert response.status_code == 403, response.text
        assert response.json()["detail"]["code"] == "permission_denied"
        assert _idempotency_records(tmp_path) == 0
    assert calls == []


def test_missing_permission_is_refused_before_cached_replay(tmp_path) -> None:
    app, _charge = _app(tmp_path, route_options={"idempotency": True})

    with LifespanTestClient(app.app, raise_server_exceptions=False) as client:
        ids = _seed(client, writer=_WRITER, reader={"grants": "charges:read"})
        first = client.post(
            "/api/admission_charges", json={"amount": 5}, headers=_headers(ids["writer"], "shared")
        )
        denied = client.post(
            "/api/admission_charges", json={"amount": 5}, headers=_headers(ids["reader"], "shared")
        )

    assert first.status_code == 201
    assert denied.status_code == 403
    assert denied.json()["detail"]["code"] == "permission_denied"
    assert "idempotency-replayed" not in denied.headers


def test_idempotent_route_without_token_is_refused(tmp_path) -> None:
    app, _charge = _app(tmp_path, route_options={"idempotency": True})

    with LifespanTestClient(app.app, raise_server_exceptions=False) as client:
        response = client.post(
            "/api/admission_charges", json={"amount": 5}, headers=_headers(None, "k1")
        )
        assert _idempotency_records(tmp_path) == 0

    assert response.status_code == 403


def test_parallel_requests_with_one_key_execute_once(tmp_path) -> None:
    calls: list[int] = []
    gate = threading.Event()
    app, _charge = _app(tmp_path, route_options={"idempotency": True}, calls=calls, gate=gate)

    with LifespanTestClient(app.app, raise_server_exceptions=False) as client:
        ids = _seed(client, writer=_WRITER)
        results: dict[str, Any] = {}

        def first_request() -> None:
            results["first"] = client.post(
                "/api/admission_charges",
                json={"amount": 5},
                headers=_headers(ids["writer"], "race"),
            )

        worker = threading.Thread(target=first_request)
        worker.start()
        try:
            for _attempt in range(200):
                if _idempotency_records(tmp_path):
                    break
                threading.Event().wait(0.01)
            second = client.post(
                "/api/admission_charges",
                json={"amount": 5},
                headers=_headers(ids["writer"], "race"),
            )
        finally:
            gate.set()
            worker.join(timeout=20)

    assert results["first"].status_code == 201, results["first"].text
    assert second.status_code in {409, 425}, second.text
    assert calls == [5]


@pytest.mark.parametrize(
    ("user_state", "status"),
    [("writer", 201), ("missing", 403), ("inactive", 403), ("reader", 403), ("anonymous", 403)],
)
def test_autostart_route_authorizes_database_user_before_service_start(
    tmp_path, user_state, status
) -> None:
    service = _Service()
    app, _charge = _app(tmp_path, route_options={"autostart": "svc"}, ctx={"svc": service})

    with LifespanTestClient(app.app, raise_server_exceptions=False) as client:
        ids = _seed(
            client,
            writer=_WRITER,
            reader={"grants": "charges:read"},
            inactive={**_WRITER, "is_active": False},
        )
        subject = {"missing": _MISSING_USER, "anonymous": None}.get(user_state, ids.get(user_state))
        response = client.post(
            "/api/admission_charges", json={"amount": 5}, headers=_headers(subject)
        )

    assert response.status_code == status, response.text
    assert service.start_calls == (1 if status == 201 else 0)
    if status == 201:
        assert response.json()["email"] == "writer@example.test"
    else:
        assert response.json()["detail"]["code"] == "permission_denied"
