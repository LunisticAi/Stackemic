from __future__ import annotations

from stackemic import GET, BaseModel, Stack


def test_route_surface_stack_without_tablename_registers_http_routes():
    class Ping(Stack(BaseModel)):
        @GET("")
        def ping(self):
            return {"ok": True}

    cfg = Ping.get_config()
    routes = [route.method_name for route in cfg.routes]
    assert "ping" in routes
    assert not hasattr(Ping, "__table__")


def test_route_surface_stack_falls_back_to_class_name_when_route_omitted():
    class PingRoute(Stack(BaseModel)):
        @GET("")
        def ping(self):
            return {"ok": True}

    config = PingRoute.get_config()
    assert any(route.path == "/pingroute" for route in config.routes)


def test_mapped_model_requires_concrete_tablename_to_map():
    class WithTable(BaseModel):
        __tablename__ = "mapped_models"
        id: int
        name: str

    assert hasattr(WithTable, "__table__")
    assert "name" in WithTable.__fields__
