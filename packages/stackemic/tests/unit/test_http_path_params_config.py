from __future__ import annotations

from stackemic import GET, BaseModel


def test_get_config_includes_path_params_for_templated_routes():
    class Item(BaseModel):
        __tablename__ = "items"
        id: int

        @GET("details/{item_id}")
        def details(self, item_id: str):
            return {"id": item_id}

    cfg = Item.get_config()
    methods = cfg.get("http_methods", {})
    assert "details" in methods
    entry = methods["details"]
    assert entry.get("route") == "details/{item_id}"
    assert entry.get("path_params") == ["item_id"]
