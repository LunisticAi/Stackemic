from __future__ import annotations

import pytest
import stackemic


def test_schema_module_is_exposed() -> None:
    assert hasattr(stackemic, "schema")


# The column types that Stackemic defines itself. Every other name is the SQLAlchemy object.
STACKEMIC_TYPES = {"UUIDType"}


def test_stackemic_defines_only_the_listed_types() -> None:
    import sqlalchemy
    import sqlalchemy.orm as sqlalchemy_orm

    own = {
        symbol
        for symbol in stackemic.schema.__all__
        if not hasattr(sqlalchemy, symbol) and not hasattr(sqlalchemy_orm, symbol)
    }
    assert own == STACKEMIC_TYPES
    for symbol in own:
        assert getattr(stackemic.schema, symbol).__module__ == "stackemic.schema"


@pytest.mark.parametrize("symbol", sorted(set(stackemic.schema.__all__) - STACKEMIC_TYPES))
def test_schema_exports_preserve_sqlalchemy_identity(symbol: str) -> None:
    import sqlalchemy
    import sqlalchemy.orm as sqlalchemy_orm

    module_value = getattr(stackemic.schema, symbol, None)
    sqlalchemy_value = None
    if hasattr(sqlalchemy, symbol):
        sqlalchemy_value = getattr(sqlalchemy, symbol, None)
    elif hasattr(sqlalchemy_orm, symbol):
        sqlalchemy_value = getattr(sqlalchemy_orm, symbol, None)

    assert module_value is not None
    assert sqlalchemy_value is not None
    assert module_value is sqlalchemy_value
