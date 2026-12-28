from __future__ import annotations

import importlib.util
from argparse import Namespace
from pathlib import Path

from stackemic import SchemaManagementConfig, Stackemic
from stackemic.databases import SQLite
from stackemic.tooling.commands.generate import _simple_generate
from stackemic.tooling.testing.helpers import LifespanTestClient as TestClient


def test_simple_generate_uses_inherited_default_identity(tmp_path: Path):
    output = tmp_path / "user.py"
    args = Namespace(
        name="User",
        tablename="users",
        output=str(output),
        fields=["name:str", "email:str"],
        timestamps=False,
        soft_delete=False,
        force=False,
    )

    code = _simple_generate(args)
    assert code == 0

    generated = output.read_text(encoding="utf-8")
    assert "class User(Stack(BaseModel)):" in generated
    assert '    __tablename__ = "users"' in generated
    assert "from stackemic.schema import Mapped, mapped_column, String" in generated
    assert "initialize_schema(" not in generated
    assert "    id: int" not in generated
    assert "    name: str" in generated


def test_stackemic_quick_start_documents_default_base_model_without_requiring_option():
    init_file = Path("packages/stackemic/src/stackemic/__init__.py")
    quick_start = init_file.read_text(encoding="utf-8")
    assert "defaults to stackemic.BaseModel" in quick_start
    assert "base_model=Model" not in quick_start


def test_generated_create_endpoint_stores_every_body_field(tmp_path: Path):
    output = tmp_path / "article.py"
    args = Namespace(
        name="ScaffoldArticle",
        tablename="scaffold_articles",
        output=str(output),
        fields=["title:str", "count:int"],
        timestamps=False,
        soft_delete=False,
        force=False,
    )
    assert _simple_generate(args) == 0

    spec = importlib.util.spec_from_file_location("generated_article", output)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    app = Stackemic(
        "generated-article",
        stacks=[module.ScaffoldArticle],
        database=SQLite(str(tmp_path / "articles.db")),
        mode="dev",
        schema_management=SchemaManagementConfig(mode="bootstrap"),
        policy_defaults={"auth": {"enabled": False}},
        project_root=tmp_path,
    )
    with TestClient(app.app) as client:
        created = client.post("/scaffold_articles", json={"title": "first", "count": 2})
        assert created.status_code == 201, created.text
        assert created.json()["title"] == "first"
        assert created.json()["count"] == 2

        listed = client.get("/scaffold_articles")
        assert listed.status_code == 200, listed.text
        assert [(row["title"], row["count"]) for row in listed.json()] == [("first", 2)]


def _generate(output: Path, *fields: str, force: bool = False) -> int:
    return _simple_generate(
        Namespace(
            name="Event",
            tablename="events",
            output=str(output),
            fields=list(fields),
            timestamps=False,
            soft_delete=False,
            force=force,
        )
    )


def test_generate_keeps_a_file_with_other_content(tmp_path: Path, capsys) -> None:
    output = tmp_path / "event.py"
    assert _generate(output, "title:str") == 0
    assert _generate(output, "title:str") == 0  # The same content is not a conflict.

    output.write_text(output.read_text() + "# my edits\n")

    assert _generate(output, "title:str") == 1
    assert "--force" in capsys.readouterr().err
    assert "# my edits" in output.read_text()
    assert _generate(output, "title:str", force=True) == 0
    assert "# my edits" not in output.read_text()


def test_generate_imports_the_types_of_the_fields(tmp_path: Path) -> None:
    output = tmp_path / "event_types.py"
    assert (
        _generate(output, "at:datetime", "on:date", "price:Decimal | None", "key:UUID", "n:int")
        == 0
    )

    spec = importlib.util.spec_from_file_location("generated_event_types", output)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    assert {"at", "on", "price", "key", "n"} <= set(module.Event.__table__.columns.keys())
