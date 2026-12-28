from __future__ import annotations

from typing import Optional

import pytest
from stackemic import GET, POST, BaseModel, Session, Stack, Stackemic
from stackemic.tooling.testing.helpers import testing_database_for

pytest.importorskip(
    "stackemic.adapters.starlette", reason="Stackemic Starlette adapter not installed"
)
pytest.importorskip("starlette")
from stackemic.tooling.testing.helpers import LifespanTestClient as TestClient


class ItemDomainError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.details: dict[str, object] = {}


class ItemNotFound(ItemDomainError):
    pass


class RevisionConflict(ItemDomainError):
    pass


class CanonicalItem(Stack(BaseModel)):
    __tablename__ = "canonical_single_mutation_items"
    __route__ = "canonical-single-items"

    key: str
    archived: bool
    revision: int

    @POST("archive")
    def archive(self, key):
        row = None
        if key:
            row = Session.query(CanonicalItem).filter_by(key=key).first()
        if row is None:
            raise ItemNotFound("item.not_found", "item was not found")
        row.archived = True
        Session.flush()
        return {"key": row.key, "archived": row.archived}

    @POST("save")
    def save(self, key, expected_revision: int | None = None):
        row = None
        if key:
            row = Session.query(CanonicalItem).filter_by(key=key).first()
        if row is None:
            if expected_revision is not None:
                raise RevisionConflict("item.revision_conflict", "item was not found for revision")
            row = CanonicalItem(key=key, archived=False, revision=1)
            Session.add(row)
            Session.flush()
            return {"key": row.key, "revision": row.revision}

        if expected_revision is None:
            raise RevisionConflict("item.revision_required", "expected revision is required")

        row.revision = expected_revision + 1
        Session.flush()
        return {"key": row.key, "revision": row.revision}


def test_stack_as_table_with_single_base():
    """A Stack(BaseModel) subclass with __tablename__ should route under
    that table name."""

    class Logs(Stack(BaseModel)):
        __tablename__ = "logs_satb"

        id: int

        @GET("")
        def get(self):
            return {"ok": True}

    sf = Stackemic("app", stacks=[Logs], prefix="/api", database=testing_database_for([Logs]))
    route_paths = {r.path for r in sf.config.routes}
    # The Logs model should have routes under /api/logs_satb or similar
    assert len(route_paths) > 0, f"Expected at least one route, got {route_paths}"
    has_logs_route = any("logs" in p.lower() for p in route_paths)
    assert has_logs_route, f"Expected a logs-related route in {route_paths}"


def test_stack_as_table_single_base_supports_self_referential_model_symbols():
    class VersionOps(Stack(BaseModel)):
        __tablename__ = "runtime_stack_versions"
        __route__ = "runtime_stack_versions"

        name: str
        version: str
        tag: Optional[str]

        @POST("")
        def post(self, name, version, tag: Optional[str] = None):
            row = VersionOps(name=name, version=version, tag=tag)
            Session.add(row)
            return {
                "name": getattr(row, "name", None),
                "version": getattr(row, "version", None),
            }

        @GET("")
        def get(self, name_filter: Optional[str] = None):
            query = Session.query(VersionOps)
            if name_filter is not None:
                query = query.filter(VersionOps.name == name_filter)
            return query.all()

    cfg = VersionOps.get_config(prefix="/api")
    versions_routes = [
        route
        for route in cfg.routes
        if route.owner == "VersionOps" and route.path == "/api/runtime_stack_versions"
    ]
    assert len(versions_routes) == 2
    assert {route.method_name for route in versions_routes} == {"get", "post"}

    get_db = testing_database_for([VersionOps])
    runtime = Stackemic(
        "stack_table_runtime",
        stacks=[VersionOps],
        database=get_db,
        prefix="/api",
        policy_defaults={"auth": {"enabled": False, "required": False}},
    )
    with TestClient(runtime.app) as client:
        created = client.post(
            "/api/runtime_stack_versions",
            json={"name": "conversation", "version": "1.2.3", "tag": "latest"},
        )
        assert created.status_code == 201
        assert created.json()["name"] == "conversation"
        assert created.json()["version"] == "1.2.3"

        listed = client.get("/api/runtime_stack_versions", params={"name_filter": "conversation"})
        assert listed.status_code == 200
        rows = listed.json()
        assert len(rows) == 1
        assert rows[0]["name"] == "conversation"
        assert rows[0]["version"] == "1.2.3"


def test_stack_as_table_single_base_inherits_basemodel_timestamp_fields():
    class Project(Stack(BaseModel)):
        __tablename__ = "runtime_stack_projects_with_timestamps"
        __route__ = "runtime_stack_projects_with_timestamps"

        name: str

        @GET("")
        def get(self):
            return Session.query(Project).order_by(Project.updated_at.desc()).all()

    cfg = Project.get_config(prefix="/api")
    route = next(
        route for route in cfg.routes if route.owner == "Project" and route.method_name == "get"
    )

    assert {"id", "created_at", "updated_at"}.issubset(Project.__table__.columns.keys())
    assert route.method_name == "get"


def test_stack_as_table_single_base_inherits_basemodel_uuid_identity():
    class Ticket(Stack(BaseModel)):
        __tablename__ = "runtime_stack_tickets_with_default_identity"
        __route__ = "runtime_stack_tickets_with_default_identity"

        name: str

        @GET("")
        def get(self):
            return Session.query(Ticket).all()

    table = Ticket.__table__
    base_table = BaseModel.__dict__["id"]

    assert [column.name for column in table.primary_key.columns] == ["id"]
    assert type(table.c.id.type) is type(base_table.type)
    assert table.c.id.type.length == 36
    assert table.c.id.default is not None
    assert callable(table.c.id.default.arg)
    assert table.c.id is not base_table


def test_stack_as_table_single_base_keeps_declared_integer_identity():
    class Counter(Stack(BaseModel)):
        __tablename__ = "runtime_stack_counters_with_declared_identity"
        __route__ = "runtime_stack_counters_with_declared_identity"

        id: int
        name: str

        @GET("")
        def get(self):
            return Session.query(Counter).all()

    assert Counter.__table__.c.id.primary_key
    assert Counter.__table__.c.id.type.python_type is int


@pytest.mark.integration
def test_query_dependent_canonical_mutations_remain_active_and_reach_authored_branches():
    config = CanonicalItem.get_config(prefix="/api")
    routes = {route.method_name: route for route in config.routes}

    for method_name in ("archive", "save"):
        route = routes[method_name]
        assert route.method_name == method_name
    assert set(routes) == {"archive", "save"}

    runtime = Stackemic(
        "canonical-single-mutations",
        stacks=[CanonicalItem],
        database=testing_database_for([CanonicalItem]),
        prefix="/api",
        policy_defaults={"auth": {"enabled": False, "required": False}},
        error_mappings={
            ItemNotFound: {"status": 404},
            RevisionConflict: {"status": 409},
        },
    )
    with TestClient(runtime.app) as client:
        created = client.post("/api/canonical-single-items/save", json={"key": "one"})
        assert created.status_code == 201
        assert created.json() == {"key": "one", "revision": 1}

        revised = client.post(
            "/api/canonical-single-items/save",
            json={"key": "one", "expected_revision": 1},
        )
        assert revised.status_code == 201
        assert revised.json() == {"key": "one", "revision": 2}

        missing_expected_revision = client.post(
            "/api/canonical-single-items/save", json={"key": "one"}
        )
        assert missing_expected_revision.status_code == 409
        assert missing_expected_revision.json()["detail"]["code"] == "item.revision_required"

        missing_revision_target = client.post(
            "/api/canonical-single-items/save",
            json={"key": "missing", "expected_revision": 7},
        )
        assert missing_revision_target.status_code == 409
        assert missing_revision_target.json()["detail"]["code"] == "item.revision_conflict"

        archived = client.post("/api/canonical-single-items/archive", json={"key": "one"})
        assert archived.status_code == 201
        assert archived.json() == {"key": "one", "archived": True}

        missing = client.post("/api/canonical-single-items/archive", json={"key": "missing"})
        assert missing.status_code == 404
        assert missing.json()["detail"]["code"] == "item.not_found"
        assert missing.json()["detail"]["code"] != "inferred_mode_inactive"
