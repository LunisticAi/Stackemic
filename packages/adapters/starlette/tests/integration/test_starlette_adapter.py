from __future__ import annotations

from stackemic import DELETE, GET, PATCH, POST, PUT, BaseModel, Stack, Stackemic
from stackemic.tooling.testing.helpers import testing_database_for


def test_starlette_adapter_builds_basic_app() -> None:
    class Item(Stack(BaseModel)):
        __tablename__ = "items_get"
        id: int

        @GET("")
        def list(self):
            return {"status": "ok"}

        @POST("")
        def create(self, name: str):
            return {"name": name}

        @DELETE("{id}")
        def delete(self, id: int):
            return None

        @PUT("{id}")
        def update(self, id: int, name: str):
            return {"id": id, "name": name}

        @PATCH("{id}")
        def partial_update(self, id: int, name: str = None):
            return {"id": id, "name": name}

    app = Stackemic("test", stacks=[Item], prefix="/api", database=testing_database_for([Item]))
    assert app.app is not None
