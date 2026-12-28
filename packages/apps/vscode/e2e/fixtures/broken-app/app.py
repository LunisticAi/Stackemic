from stackemic import BaseModel, GET, POST, Stack, Stackemic
from stackemic.databases import SQLite
import payments


class Mascots(Stack(BaseModel)):
    __tablename__ = "mascots"

    name: str

    @GET("{mascot_id}/frames")
    def frames(self) -> list[BaseModel]:
        return []

    @POST
    def create(name) -> BaseModel:
        return None

    @GET(route="everything")
    def everything(self) -> list[BaseModel]:
        return []


api = Stackemic("e2e-broken", stacks=[Mascots], database=SQLite("e2e_broken.db"))
