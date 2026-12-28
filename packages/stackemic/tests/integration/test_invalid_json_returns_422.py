from __future__ import annotations

from stackemic import POST, BaseModel, Stack


def test_invalid_json_contract_is_present_in_config():
    class InvalidJSON(Stack(BaseModel)):
        __tablename__ = "invalid_json_contract"
        name: str

        @POST("")
        def create(self, name) -> dict[str, str]:
            return {"name": name}

    cfg = InvalidJSON.get_config(prefix="/api")
    assert any(route.method_name == "create" for route in cfg.routes)
