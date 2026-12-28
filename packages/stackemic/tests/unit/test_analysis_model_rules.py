from pathlib import Path

from stackemic.tooling.analysis.reconciler import reconcile_source_metadata
from stackemic.tooling.analysis.rules_model import check_model_metadata
from stackemic.tooling.analysis.source_index import index_source

SOURCE = """\
from stackemic import Model

class User(Model):
    __model_plugins__ = ["x"]
    __enums__ = {"name": ["x"], "missing_field": {"draft": "Draft"}}
    __constraints__ = []
    __tenant_key__ = "tenant_id"
    __bad_magic__ = "v"
    name: str
    tenant_id: str
"""


def test_model_metadata_diagnostics() -> None:
    source = index_source(Path("/tmp/model.py"), SOURCE)
    diags = check_model_metadata(reconcile_source_metadata(source, None))
    codes = {d.code for d in diags}
    assert "STACKEMIC_ENUM_FIELD_UNKNOWN" in codes
    assert "STACKEMIC_LEGACY_MODEL_PLUGINS_REMOVED" in codes
    assert "STACKEMIC_MAGIC_UNKNOWN" in codes
    assert not any("__constraints__" in diagnostic.message for diagnostic in diags)
    assert not any("__tenant_key__" in diagnostic.message for diagnostic in diags)


def test_factory_template_allows_generated_name_metadata() -> None:
    source = index_source(
        Path("/tmp/factory.py"),
        """\
from stackemic import BaseModel, Factory, Stack

class Runs(Factory):
    for item in data.items:
        class ItemRun(Stack(BaseModel)):
            __name__ = f"{item.name}Run"
            __tablename__ = f"{item.slug}_runs"
            status: str
""",
    )

    factory_models = [model for model in source.models if model.name == "ItemRun"]
    assert len(factory_models) == 1
    assert factory_models[0].is_factory_template is True

    diags = check_model_metadata(reconcile_source_metadata(source, None))
    codes = {d.code for d in diags}
    assert "STACKEMIC_MAGIC_UNKNOWN" not in codes
    assert "STACKEMIC_METADATA_MODEL_MISSING" not in codes


def test_documented_model_settings_are_recognized() -> None:
    names = (
        "__auth__",
        "__policies__",
        "__validation__",
        "__resilience__",
        "__events__",
        "__audit__",
        "__network__",
        "__namespace__",
        "__embedded__",
    )
    settings = "".join(f"    {name} = {{}}\n" for name in names)
    source = index_source(
        Path("/tmp/settings.py"),
        "from stackemic import BaseModel, Stack\n\nclass User(Stack(BaseModel)):\n"
        '    __tablename__ = "users"\n' + settings,
    )

    diags = check_model_metadata(reconcile_source_metadata(source, None))

    assert [d.message for d in diags if d.code == "STACKEMIC_MAGIC_UNKNOWN"] == []
