"""Source facts that place app graph hints: columns, line ends, calls, and the app."""

from __future__ import annotations

from pathlib import Path

from stackemic.tooling.analysis.source_index import index_source

SOURCE = """from stackemic import GET, POST, BaseModel, Session, Stack, Stackemic
from stackemic.schema import ForeignKey, Integer, Mapped, String, mapped_column

from .tags import Tags


class Item(Stack(BaseModel)):
    __tablename__ = "items"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    code: Mapped[str] = mapped_column(
        String(20), unique=True
    )
    tag_id: Mapped[int] = mapped_column(ForeignKey("tags.id"), nullable=True)

    @POST
    def create(
        self,
        name,
    ) -> BaseModel:
        item = Item(name=name)
        Session.add(item)
        Tags.attach(item.id, "new")
        return item


api = Stackemic(
    "shop",
    stacks=[
        Item,
        Tags,
    ],
    prefix="/api",
)
"""


def _index():
    return index_source(Path("/tmp/shop/catalog.py"), SOURCE)


def _model(name: str):
    return next(model for model in _index().models if model.name == name)


def test_fields_carry_column_constraints_and_statement_end() -> None:
    fields = {field.name: field for field in _model("Item").fields}

    assert fields["id"].column.primary_key is True
    assert fields["id"].column.column_type == "Integer"
    assert fields["name"].column.nullable is False
    assert fields["name"].column.column_type == "String(120)"
    assert fields["code"].column.unique is True
    assert fields["code"].statement_end_line == 14
    assert fields["tag_id"].column.foreign_table == "tags"
    assert fields["tag_id"].column.nullable is True


def test_methods_carry_their_signature_end_and_local_constructors() -> None:
    method = next(method for method in _model("Item").methods if method.name == "create")

    assert method.header_end_line == 21
    assert method.local_constructors == (("item", "Item"),)


def test_attribute_calls_carry_their_arguments_and_call_range() -> None:
    method = next(method for method in _model("Item").methods if method.name == "create")
    calls = {
        reference.name: reference
        for reference in method.body_references
        if reference.kind == "attribute_call"
    }

    assert calls["Session.add"].arguments == ("item",)
    assert calls["Session.add"].call_range.end_line == 23
    assert calls["Tags.attach"].arguments == ("item.id", "'new'")


def test_the_application_call_is_indexed_with_its_stacks() -> None:
    (app,) = _index().app_calls

    assert app.range.start_line == 28
    assert app.stacks == ("Item", "Tags")
    assert app.stacks_range.end_line == 33
    assert app.name_range.start_line == 28


def test_relative_imports_keep_their_level() -> None:
    imports = {item.local_name: item for item in _index().imports}

    assert (imports["Tags"].module, imports["Tags"].level) == ("tags", 1)


def test_a_method_named_after_its_verb_has_its_name_as_decorator_range() -> None:
    source = (
        "from stackemic import BaseModel, Stack\n\n"
        "class Users(Stack(BaseModel)):\n"
        "    def get(self) -> list[BaseModel]:\n"
        "        return []\n"
    )
    (method,) = index_source(Path("/tmp/users.py"), source).models[0].methods
    (decorator,) = method.decorators

    assert decorator.name == "GET"
    assert decorator.range == method.name_range
    assert decorator.name_range == method.name_range
