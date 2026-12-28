from stackemic import BaseModel
from stackemic.core.stacks.constellation import Constellation_factory


def test_stackplugin_injection():
    """Constellation_factory composes models and exposes get_ingested_models."""

    class A(BaseModel):
        __tablename__ = "plugin_a"
        id: int

    class B(BaseModel):
        __tablename__ = "plugin_b"
        id: int

    ConstellationCls = Constellation_factory(A, B)

    assert ConstellationCls.get_ingested_models()
    assert hasattr(ConstellationCls, "get_ingested_models")
    ingested = ConstellationCls.get_ingested_models()
    assert A.__name__ in ingested and B.__name__ in ingested
