from stackemic import GET, BaseModel, Stack


class User(Stack(BaseModel)):
    name: str

    @GET()
    def list(name: str):
        return {"ok": True}
