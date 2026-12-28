"""Integration tests for auth/permission hooks through the Starlette adapter.

Covers:
- 403 when permission hook denies access
- 200 when permission hook allows access
- Permission check with roles
- Routes without permissions= bypass the hook entirely
- Superuser pattern (hook inspects request and bypasses)
"""

from __future__ import annotations

import pytest

pytest.importorskip("stackemic.adapters.starlette")


from stackemic.access import Access
from stackemic.tooling.testing.helpers import testing_database_for

try:
    from stackemic.tooling.testing.helpers import LifespanTestClient as TestClient

    STARLETTE_AVAILABLE = True
except ImportError:
    STARLETTE_AVAILABLE = False

from stackemic import DELETE, GET, POST, BaseModel, Stack, Stackemic
from stackemic.core.contracts.config import RouteSpec
from stackemic.core.errors import PermissionDeniedError

pytestmark = pytest.mark.skipif(not STARLETTE_AVAILABLE, reason="Starlette not installed")


# ---------------------------------------------------------------------------
# Models
# ---------------------------------------------------------------------------

ACCESS = Access(permissions=("read", "write"))


class AuthItem(Stack(BaseModel)):
    __tablename__ = "auth_items"
    id: int

    @GET("", permissions=["read"])
    def list(self):
        return [{"id": 1, "name": "public"}]

    @POST("", permissions=["write"])
    def create(self, name: str):
        return {"id": 2, "name": name}

    @DELETE("/{id}", permissions=["admin"])
    def delete(self, id: int):
        return {}

    @GET("open", auth={"enabled": False})
    def open_route(self):
        """Route with no permissions — should always pass."""
        return {"access": "open"}


# ---------------------------------------------------------------------------
# Permission hooks
# ---------------------------------------------------------------------------


def deny_all(spec: RouteSpec, request, config) -> None:
    """Permission hook that always denies."""
    raise PermissionDeniedError("Access denied")


def allow_all(spec: RouteSpec, request, config) -> None:
    """Permission hook that always allows."""
    pass


def role_checker(spec: RouteSpec, request, config) -> None:
    """Permission hook that checks X-Role header against spec.permissions."""
    role = request.headers.get("x-role", "")
    required = spec.permissions
    if required and role not in required:
        raise PermissionDeniedError(f"Role '{role}' not in {required}")


def superuser_bypass(spec: RouteSpec, request, config) -> None:
    """Permission hook that allows superusers through."""
    if request.headers.get("x-superuser") == "true":
        return
    role = request.headers.get("x-role", "")
    if role not in spec.permissions:
        raise PermissionDeniedError("Insufficient permissions")


# ---------------------------------------------------------------------------
# Tests: 403 without permission
# ---------------------------------------------------------------------------


class TestPermissionDeniedError:
    """Permission hook denies access → 403."""

    def test_get_returns_403_when_denied(self):
        app = Stackemic(
            "auth_deny",
            stacks=[AuthItem],
            access=ACCESS,
            prefix="/api",
            auth_policy=deny_all,
            database=testing_database_for([AuthItem]),
        )
        client = TestClient(app.app, raise_server_exceptions=False)
        r = client.get("/api/auth_items")
        assert r.status_code == 403
        body = r.json()
        assert body["detail"]["code"] == "permission_denied"

    def test_post_returns_403_when_denied(self):
        app = Stackemic(
            "auth_deny_post",
            stacks=[AuthItem],
            access=ACCESS,
            prefix="/api",
            auth_policy=deny_all,
            database=testing_database_for([AuthItem]),
        )
        client = TestClient(app.app, raise_server_exceptions=False)
        r = client.post("/api/auth_items", json={"name": "test"})
        assert r.status_code == 403

    def test_delete_returns_403_when_denied(self):
        app = Stackemic(
            "auth_deny_del",
            stacks=[AuthItem],
            access=ACCESS,
            prefix="/api",
            auth_policy=deny_all,
            database=testing_database_for([AuthItem]),
        )
        client = TestClient(app.app, raise_server_exceptions=False)
        r = client.delete("/api/auth_items/1")
        assert r.status_code == 403


# ---------------------------------------------------------------------------
# Tests: 200 with allowed permission
# ---------------------------------------------------------------------------


class TestPermissionAllowed:
    """Permission hook allows access → 200."""

    def test_get_returns_200_when_allowed(self):
        app = Stackemic(
            "auth_allow",
            stacks=[AuthItem],
            access=ACCESS,
            prefix="/api",
            auth_policy=allow_all,
            database=testing_database_for([AuthItem]),
        )
        client = TestClient(app.app)
        r = client.get("/api/auth_items")
        assert r.status_code == 200
        assert r.json() == [{"id": 1, "name": "public"}]

    def test_post_returns_201_when_allowed(self):
        app = Stackemic(
            "auth_allow_post",
            stacks=[AuthItem],
            access=ACCESS,
            prefix="/api",
            auth_policy=allow_all,
            database=testing_database_for([AuthItem]),
        )
        client = TestClient(app.app)
        r = client.post("/api/auth_items", json={"name": "new"})
        assert r.status_code == 201
        assert r.json() == {"id": 2, "name": "new"}


# ---------------------------------------------------------------------------
# Tests: Role-based permission
# ---------------------------------------------------------------------------


class TestRoleBasedPermission:
    """Permission hook checks X-Role header against spec.permissions."""

    def setup_method(self):
        self.app = Stackemic(
            "auth_roles",
            stacks=[AuthItem],
            access=ACCESS,
            prefix="/api",
            auth_policy=role_checker,
            database=testing_database_for([AuthItem]),
        )
        self.client = TestClient(self.app.app, raise_server_exceptions=False)

    def test_correct_role_passes(self):
        r = self.client.get("/api/auth_items", headers={"X-Role": "read"})
        assert r.status_code == 200

    def test_wrong_role_denied(self):
        r = self.client.get("/api/auth_items", headers={"X-Role": "write"})
        assert r.status_code == 403

    def test_no_role_denied(self):
        r = self.client.get("/api/auth_items")
        assert r.status_code == 403

    def test_admin_role_for_delete(self):
        r = self.client.delete("/api/auth_items/1", headers={"X-Role": "admin"})
        assert r.status_code == 204

    def test_read_role_cannot_delete(self):
        r = self.client.delete("/api/auth_items/1", headers={"X-Role": "read"})
        assert r.status_code == 403


# ---------------------------------------------------------------------------
# Tests: Routes without permissions bypass hook
# ---------------------------------------------------------------------------


class TestNoPermissionsRoute:
    """Routes with no permissions= skip the permission hook entirely."""

    def test_open_route_passes_with_deny_all_hook(self):
        app = Stackemic(
            "auth_open",
            stacks=[AuthItem],
            access=ACCESS,
            prefix="/api",
            auth_policy=deny_all,
            policy_defaults={"auth": {"required": False}},
            database=testing_database_for([AuthItem]),
        )
        client = TestClient(app.app)
        r = client.get("/api/auth_items/open")
        assert r.status_code == 200
        assert r.json() == {"access": "open"}


# ---------------------------------------------------------------------------
# Tests: Superuser bypass
# ---------------------------------------------------------------------------


class TestSuperuserBypass:
    """Superuser header bypasses permission checks."""

    def setup_method(self):
        self.app = Stackemic(
            "auth_super",
            stacks=[AuthItem],
            access=ACCESS,
            prefix="/api",
            auth_policy=superuser_bypass,
            database=testing_database_for([AuthItem]),
        )
        self.client = TestClient(self.app.app, raise_server_exceptions=False)

    def test_superuser_bypasses_permission(self):
        r = self.client.delete(
            "/api/auth_items/1",
            headers={"X-Superuser": "true"},
        )
        assert r.status_code == 204

    def test_non_superuser_needs_role(self):
        r = self.client.delete("/api/auth_items/1")
        assert r.status_code == 403

    def test_non_superuser_with_correct_role_passes(self):
        r = self.client.delete(
            "/api/auth_items/1",
            headers={"X-Role": "admin"},
        )
        assert r.status_code == 204
