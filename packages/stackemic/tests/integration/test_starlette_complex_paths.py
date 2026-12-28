from __future__ import annotations

from stackemic import POST, BaseModel, Stack


def test_complex_paths_config_exists():
    class User(BaseModel):
        __tablename__ = "users_complex_paths"
        id: int

        @POST("resolve")
        def resolve(self, prefer_alice):
            return prefer_alice

    cfg = Stack(User).get_config(prefix="/api")
    resolve_routes = [route for route in cfg.routes if route.method_name == "resolve"]
    assert len(resolve_routes) == 1
    assert resolve_routes[0].path.endswith("/resolve")
