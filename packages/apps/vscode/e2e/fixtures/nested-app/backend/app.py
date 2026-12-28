from stackemic import GET, POST, BaseModel, Session, Stack, Stackemic
from stackemic.databases import SQLite
from stackemic.schema import Integer, Mapped, String, mapped_column


class Item(Stack(BaseModel)):
    __tablename__ = "items"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)

    @POST
    def create(self, name) -> BaseModel:
        item = Item(name=name)
        Session.add(item)
        Session.commit()
        return item

    @GET("everything")
    def list_all(self) -> list[BaseModel]:
        return Session.query(Item).all()


class Tag(BaseModel):
    __tablename__ = "tags"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    label: Mapped[str] = mapped_column(String(40), nullable=False)


class Tags(Stack(Tag)):
    @GET
    def popular(self) -> list[BaseModel]:
        return Session.query(Tag).all()


api = Stackemic(
    "e2e-backend",
    stacks=[Item, Tags],
    database=SQLite("e2e_backend.db"),
    mode="dev",
    schema_management={"mode": "bootstrap"},
    prefix="/api",
    policy_defaults={"auth": {"enabled": False, "required": False}},
)
app = api.app
