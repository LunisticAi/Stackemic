from __future__ import annotations

from stackemic import GET, BaseModel, Stack


def test_route_only_stack_uses_class_name_when_route_not_set():
    class Ping(Stack(BaseModel)):
        @GET("")
        def ping(self):
            return {"ok": True}

    route_paths = [route.path for route in Ping.get_config(prefix="/api").routes]
    assert any(path in {"/api/ping", "/api/ping/"} for path in route_paths)


def test_route_only_stack_config_uses_route_base_in_route_paths():
    class StackRouteWithName(Stack(BaseModel)):
        __route__ = "health"

        @GET("")
        def ping(self):
            return {"ok": True}

    cfg = StackRouteWithName.get_config(prefix="/api")
    route_paths = [route.path for route in cfg.routes]
    assert "/api/health" in route_paths
