from __future__ import annotations

from stackemic.databases import SQLite


def test_schema_adapter_integrity_check_is_explicit() -> None:
    runtime = SQLite().build()

    report = runtime.schema.check_integrity()

    assert report.ok is True
    assert report.foreign_key_violations == ()
    assert report.integrity_messages == ("ok",)


def test_schema_adapter_writes_and_inspects_nothing() -> None:
    schema = SQLite().build().schema

    assert not hasattr(schema, "initialize")
    assert not hasattr(schema, "create_missing")
    assert not hasattr(schema, "inspect")
