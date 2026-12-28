from __future__ import annotations

import logging
from unittest.mock import MagicMock, patch

import pytest
from stackemic.runtime.serve.live.hotswaps import HotSwapRegistry


def test_find_schema_dependents_logs_inspection_failure(caplog) -> None:
    caplog.set_level(logging.WARNING)
    app = type("App", (), {"session_factory": None, "_factory_manifest": []})()
    registry = HotSwapRegistry(app)

    class BogusEngine:
        name = "bogus"

    result = registry._find_schema_dependents("test_table", BogusEngine())
    assert result == []
    assert any(
        "Hotswap dependency inspection failed" in record.message for record in caplog.records
    )


def test_find_schema_dependents_logs_foreign_key_failure(caplog) -> None:
    caplog.set_level(logging.WARNING)
    app = type("App", (), {"session_factory": None, "_factory_manifest": []})()
    registry = HotSwapRegistry(app)

    mock_inspector = MagicMock()
    mock_inspector.get_table_names.return_value = {"test_table", "other_table"}
    mock_inspector.get_foreign_keys.side_effect = RuntimeError("FK inspection failed")

    session = MagicMock()
    session.execute.return_value.fetchall.return_value = []
    with patch("stackemic.runtime.serve.live.hotswaps.sa_inspect", return_value=mock_inspector):
        result = registry._find_schema_dependents("test_table", session)
    assert result == []
    assert any(
        "Hotswap foreign-key inspection failed" in record.message for record in caplog.records
    )


def test_startup_upsert_logs_rollback_on_failure(caplog) -> None:
    caplog.set_level(logging.WARNING)

    app = type(
        "App",
        (),
        {
            "session_factory": MagicMock(),
            "_factory_manifest": [{"hotswap": True, "factory": "TestFactory", "artefacts": []}],
        },
    )()
    registry = HotSwapRegistry(app)
    registry._do_startup_upsert = MagicMock(side_effect=ValueError("upsert failed"))

    engine = MagicMock()

    with pytest.raises(ValueError) as caught:
        registry.startup_upsert(engine)

    session_context = app.session_factory.return_value
    db_session = session_context.__enter__.return_value
    db_session.rollback.assert_called_once_with()
    session_context.__exit__.assert_called_once()
    exc_type, exc, _traceback = session_context.__exit__.call_args.args
    assert exc_type is ValueError
    assert exc is caught.value
    assert any("Hotswap startup upsert failed" in record.message for record in caplog.records)
