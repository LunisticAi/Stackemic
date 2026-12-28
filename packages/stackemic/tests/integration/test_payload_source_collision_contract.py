from __future__ import annotations

from stackemic import GET, POST, BaseModel, Stack


def test_payload_source_collision_routes_are_present_in_config():
    class CollisionBodyQuery(BaseModel):
        __tablename__ = "collision_body_query"
        id: int

        @POST("")
        def create(self, name):
            return {"name": name}

    class CollisionBodyPath(BaseModel):
        __tablename__ = "collision_body_path"
        id: int

        @POST("{id}")
        def update(self, id, name=None):
            return {"id": id, "name": name}

    class CollisionQueryPath(BaseModel):
        __tablename__ = "collision_query_path"
        id: int

        @GET("{id}")
        def read(self, id):
            return {"id": id}

    cfg = Stack(CollisionBodyQuery, CollisionBodyPath, CollisionQueryPath).get_config(prefix="/api")
    assert {route.method_name for route in cfg.routes} >= {"create", "update", "read"}
